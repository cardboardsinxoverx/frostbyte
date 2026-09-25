"""FrostByte — Bathymetry (seabed depth, profiles and terrain statistics).

The rendered half of the bathymetry tool: a fixed area or route in, a dated PNG
out, into the Jobs panel and Documents/FrostByte like every other product. Its
sibling is the interactive browser tool in `bathy/`, which is for *exploring* —
click a spot, drag a box, follow a hunch. This one is for *producing*: the same
seabed, framed for a briefing.

Both frontends share one engine and cannot drift apart on what a depth is:

    fb_bathy_location   free text -> GeoJSON (coords, place names, UTM, files)
    fb_bathy_sources    NOAA NCEI DEM fetch, source tiering, caching
    fb_bathy_terrain    slope, aspect, TRI, VRM, stats, contours, colour ramps

DATA — NOAA NCEI's DEM_global_mosaic ImageServer, which is genuinely
multi-resolution: CUDEM at 1/9 to 1/3 arc-second (~3-10 m) in US coastal
waters, SRTM15+/GEBCO-class 15 arc-second (~450 m) elsewhere, with NCEI's
DEM_all as the fallback tier. Every map reports which source answered and at
what cell size, because the difference between those two is three orders of
magnitude and the map itself cannot show you which one you got. Point products
also cross-check against GMRT — a second dataset built by a different group
agreeing is much stronger evidence than one number alone.

REFERENCED TO MSL, NOT A CHART DATUM. Every source here is a gridded,
interpolated model built from surveys of mixed age and quality, referenced to
approximately mean sea level rather than to a chart datum such as MLLW or LAT.
At low water the real depth can therefore be LESS than shown, which is the
direction that grounds a vessel. Not for navigation — use official ENC/S-57
charts for that.

SIGN CONVENTION, fixed throughout: the rasters store ELEVATION, so below sea
level is negative and `depth` is its positive mirror. A cell at or above zero
is land and is reported as land, never as a depth of zero.

PRODUCTS:
  depth    Seabed elevation fill + depth contours + area statistics
  slope    Seabed gradient (Horn 3x3), degrees
  rugged   Vector Ruggedness Measure (Sappington), 0-1 — separates ruggedness
           from steepness, which is why benthic habitat work prefers it
  profile  Depth cross-section along a route, sampled at even geodesic steps
  point    Spot depth with its GMRT cross-check, on its own close-up

USAGE:
  python3 bathymetry_maps.py depth   out.png --location "Monterey Bay"
  python3 bathymetry_maps.py depth   out.png --extent -122.2 -121.75 36.55 36.95
  python3 bathymetry_maps.py slope   out.png --location "bbox:-64,17,-63,18"
  python3 bathymetry_maps.py profile out.png --location "@track.gpx"
  python3 bathymetry_maps.py profile out.png --route "36.6,-122.0 36.8,-122.6"
  python3 bathymetry_maps.py point   out.png --location "11 21N 142 12E"

`--location` takes anything fb_bathy_location understands: decimal degrees,
DDM/DMS, hemisphere letters, `utm:`, `bbox:`, a plus code, a marine or coastal
place name, `@file.gpx/.kml/.csv/.geojson`, or pasted GeoJSON.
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
import sys
import math
import logging
import argparse

import numpy as np

# Import fb_paths early: it hardens stdio to UTF-8, without which the ✅ in the
# save line raises UnicodeEncodeError on a Windows console and kills the render
# after the work is already done.
try:
    import fb_paths                                            # noqa: F401
except Exception:                                              # noqa: BLE001
    fb_paths = None

import fb_bathy_location as bathy_loc
import fb_bathy_sources as bathy_src
import fb_bathy_terrain as bathy_terr
import fb_softfail            # records a layer this file draws but loses

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger("bathymetry")

AREA_PRODUCTS = ("depth", "slope", "rugged")
PRODUCTS = AREA_PRODUCTS + ("profile", "point")

TITLES = {
    "depth":   "Seabed Depth",
    "slope":   "Seabed Slope",
    "rugged":  "Seabed Ruggedness",
    "profile": "Seabed Profile",
    "point":   "Spot Depth",
}

# Lead with the FACT, not the prohibition. "Not for navigation" alone says
# neither which navigation nor why, so it reads as boilerplate and gets
# skipped. The datum is the actual constraint: referenced to approximately mean
# sea level rather than a chart datum (MLLW/LAT), so at low water the real
# depth can be LESS than shown — which is the direction that grounds a vessel.
DISCLAIMER = "Modeled seabed — referenced to MSL, not chart datum"

# Default box drawn around a bare point, in degrees of latitude. ~0.5 deg is
# about 55 km, wide enough to show the shelf/slope context a single number has
# none of; `point` zooms tighter because the subject is the one location.
DEFAULT_SPAN = 0.5
POINT_SPAN = 0.2


def _default_out(product):
    base = os.path.join(fb_paths.OUTPUT_DIR, "bathymetry") if fb_paths else "output"
    return os.path.join(base, f"bathy_{product}.png")


# ===========================================================================
# geometry helpers
# ===========================================================================
def _coords_of(geometry):
    """Every [lon, lat] pair in a GeoJSON geometry, whatever its type."""
    def walk(node):
        if (isinstance(node, (list, tuple)) and len(node) == 2
                and all(isinstance(v, (int, float)) for v in node)):
            yield [float(node[0]), float(node[1])]
            return
        if isinstance(node, (list, tuple)):
            for child in node:
                yield from walk(child)
    return list(walk(geometry.get("coordinates", [])))


def _bbox_of(geometry):
    """(west, south, east, north) enclosing a geometry."""
    pts = _coords_of(geometry)
    if not pts:
        raise ValueError("geometry has no coordinates")
    lons = [p[0] for p in pts]
    lats = [p[1] for p in pts]
    return min(lons), min(lats), max(lons), max(lats)


def _box_around(lat, lon, span_lat):
    """A box `span_lat` degrees tall, centred on a point and roughly SQUARE ON
    THE GROUND — longitude degrees shrink by cos(lat), so a box with equal
    degree spans is a thin sliver near the poles and the map would be drawn to
    a badly distorted aspect."""
    half_lat = span_lat / 2.0
    half_lon = half_lat / max(math.cos(math.radians(lat)), 0.05)
    return (lon - half_lon, lat - half_lat, lon + half_lon, lat + half_lat)


def _sane_box(bbox, warnings):
    """Keep the drawn box within a printable aspect ratio.

    A route or a hand-typed bbox is often extremely long and thin (a 2-degree
    transect 0.02 degrees wide). _ocean_figure sizes the figure from the box's
    aspect, so that shape produces a metres-tall canvas — or a sliver — instead
    of a map. Pad the SHORT side out rather than cropping the long one, so no
    requested ground is ever silently dropped.
    """
    w, s, e, n = bbox
    if e <= w or n <= s:
        raise ValueError("box must have east > west and north > south")
    mid_lat = (s + n) / 2.0
    # Ground aspect, not degree aspect — same cos(lat) reason as above.
    span_x = (e - w) * max(math.cos(math.radians(mid_lat)), 0.05)
    span_y = (n - s)
    lo, hi = 0.5, 2.2                                   # width:height limits
    ratio = span_x / span_y
    if ratio > hi:                                      # too wide -> grow height
        want_y = span_x / hi
        pad = (want_y - span_y) / 2.0
        s, n = s - pad, n + pad
        warnings.append(f"Box padded {pad * 2:.3f}° taller to keep a readable aspect.")
    elif ratio < lo:                                    # too tall -> grow width
        want_x = span_y * lo
        pad_deg = (want_x - span_x) / max(math.cos(math.radians(mid_lat)), 0.05) / 2.0
        w, e = w - pad_deg, e + pad_deg
        warnings.append(f"Box padded {pad_deg * 2:.3f}° wider to keep a readable aspect.")
    s, n = max(s, -89.9), min(n, 89.9)
    return (w, s, e, n)


def _pad_route(bbox, frac=0.18):
    """Grow a route's bounding box so the track is not drawn on the frame."""
    w, s, e, n = bbox
    dx = max((e - w) * frac, 0.02)
    dy = max((n - s) * frac, 0.02)
    return (w - dx, s - dy, e + dx, n + dy)


def _parse_route(text):
    """`--route "36.6,-122.0 36.8,-122.6"` -> [[lon, lat], ...].

    Human order (lat first) on the way in, GeoJSON order (lon first) on the way
    out — the flip is the single most common bug in this kind of code, so it
    happens here and nowhere else.
    """
    pts = []
    for chunk in str(text).replace(";", " ").split():
        bits = [b for b in chunk.split(",") if b.strip()]
        if len(bits) != 2:
            raise ValueError(f"route waypoint {chunk!r} is not lat,lon")
        lat, lon = float(bits[0]), float(bits[1])
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            raise ValueError(f"route waypoint {chunk!r} is out of range")
        pts.append([lon, lat])
    if len(pts) < 2:
        raise ValueError("a route needs at least two waypoints")
    return pts


def _resolve(args, warnings):
    """--location / --extent / --route -> a Resolved, with its warnings kept.

    Ambiguity is surfaced, never guessed: whatever the parser flagged (a swapped
    axis order, a gazetteer with several matches, a UTM band letter that is not
    a hemisphere) is carried through onto the finished map.
    """
    if args.extent:
        w, e, s, n = (float(v) for v in args.extent)
        geom = {"type": "Polygon", "coordinates": [[[w, s], [e, s], [e, n], [w, n], [w, s]]]}
        return bathy_loc.Resolved(kind=bathy_loc.KIND_AREA, geometry=geom,
                                  label=(f"{bathy_loc.fmt_lat(s)}..{bathy_loc.fmt_lat(n)}, "
                                         f"{bathy_loc.fmt_lon(w)}..{bathy_loc.fmt_lon(e)}"),
                                  how="explicit --extent")
    if args.route:
        pts = _parse_route(args.route)
        return bathy_loc.Resolved(
            kind=bathy_loc.KIND_LINE,
            geometry={"type": "LineString", "coordinates": pts},
            label=f"{len(pts)}-leg route from {bathy_loc.fmt_point(pts[0][1], pts[0][0])}",
            how="explicit --route")
    if not args.location:
        raise ValueError("need --location, --extent or --route")
    res = bathy_loc.parse(args.location)
    warnings.extend(res.warnings)
    if res.candidates:
        alt = res.candidates[0].get("label", "another match")
        warnings.append(f"{len(res.candidates)} other place(s) matched — e.g. {alt}.")
    return res


# ===========================================================================
# formatting
# ===========================================================================
def _num(value, unit="", digits=0, none="—"):
    if value is None or (isinstance(value, float) and not math.isfinite(value)):
        return none
    if abs(value) >= 1000:
        return f"{value:,.{digits}f}{unit}"
    return f"{value:.{digits}f}{unit}"


def _plural(n, word):
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def _depth_word(elev):
    """A single elevation as a human sentence, honest about land."""
    if elev is None:
        return "no data at this location"
    if elev >= 0:
        return f"{_num(elev, ' m', 0)} ABOVE sea level — this is land, not a depth"
    return f"{_num(-elev, ' m', 0)} deep"


# ===========================================================================
# shared furniture
# ===========================================================================
def _scaffold():
    """The gfswave/marine figure scaffold, imported late so `--help` and an
    argument error cost nothing (cartopy + xarray are seconds of import)."""
    from gfswave_maps import (_ocean_figure, _finish, _glass_cbar, _TEXT_OUTLINE,
                              _LINE_OUTLINE, GLASS_ACCENT, GLASS_FILL)
    return dict(ocean_figure=_ocean_figure, finish=_finish, glass_cbar=_glass_cbar,
                text_outline=_TEXT_OUTLINE, line_outline=_LINE_OUTLINE,
                accent=GLASS_ACCENT, fill=GLASS_FILL)


def _draw_frame(ax, sc, scale='10m'):
    """Coastline, borders and graticule — but NO land fill.

    Every other map in the suite paints land opaque. Here the DEM's own land
    shading above sea level is data (it is what makes the coastline read as the
    zero crossing of the ramp), so a fill would hide the product's own answer.
    """
    import cartopy.feature as cfeature
    ax.add_feature(cfeature.COASTLINE.with_scale(scale), linewidth=1.1,
                   edgecolor=sc['accent'], zorder=4.5)
    ax.add_feature(cfeature.BORDERS.with_scale(scale), linewidth=0.8,
                   edgecolor=sc['accent'], alpha=0.85, zorder=4.5)
    ax.add_feature(cfeature.STATES.with_scale(scale), linewidth=0.4,
                   edgecolor=sc['accent'], alpha=0.55, zorder=4.4)
    gl = ax.gridlines(draw_labels=True, alpha=0.45, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=5,
                      path_effects=sc['line_outline'])
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 10, 'color': 'white', 'path_effects': sc['text_outline']}
    gl.ylabel_style = {'size': 10, 'color': 'white', 'path_effects': sc['text_outline']}


def _stats_panel(fig, geom, sc, items, x_frac, w_frac, columns=4):
    """A glass panel of label/value pairs in the bottom margin, laid out to the
    same geometry as _glass_cbar so the two sit level beside each other."""
    from matplotlib.patches import FancyBboxPatch

    x0, w, fig_h = geom['x0'], geom['w'], geom['fig_h']
    panel_y, panel_h = 0.14 / fig_h, 1.16 / fig_h
    px = x0 + x_frac * w
    pw = w_frac * w
    fig.add_artist(FancyBboxPatch((px, panel_y), pw, panel_h,
                   boxstyle="round,pad=0,rounding_size=0.008",
                   transform=fig.transFigure, facecolor=sc['fill'], alpha=0.85,
                   edgecolor=sc['accent'], linewidth=1.5, zorder=30.5,
                   mutation_aspect=0.5))
    rows = max(1, math.ceil(len(items) / columns))
    pad_x, pad_y = 0.012 * pw, 0.10 * panel_h
    cell_w = (pw - 2 * pad_x) / columns
    cell_h = (panel_h - 2 * pad_y) / rows
    for i, (label, value) in enumerate(items):
        col, row = i % columns, i // columns
        cx = px + pad_x + col * cell_w
        top = panel_y + panel_h - pad_y - row * cell_h
        tl = fig.text(cx, top - 0.30 * cell_h, str(label).upper(), fontsize=7.0,
                      color='#9AA0A6', ha='left', va='center', zorder=31,
                      fontweight='bold')
        tv = fig.text(cx, top - 0.72 * cell_h, str(value), fontsize=9.5,
                      color='white', ha='left', va='center', fontweight='bold',
                      zorder=31, path_effects=sc['text_outline'])
        # Same reason as the profile panel: a wide depth range or a long source
        # name must not cross the glass border or the next column.
        for t in (tl, tv):
            _fit_text(fig, t, cx + cell_w - 0.006)


def _fit_text(fig, artist, max_right, floor=6.0):
    """Shrink a text until its right edge sits inside `max_right` (a figure
    fraction).

    Sizing by character count does not survive a longer dataset name, a
    different font or a narrower panel — "NOAA NCEI DEM global mosaic" cleared
    a 4-column strip and ran out through the border of a 2-column one. Measure
    the drawn extent instead."""
    try:
        rend = fig.canvas.get_renderer()
    except AttributeError:                                     # not yet drawn
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
    while artist.get_fontsize() > floor:
        if artist.get_window_extent(renderer=rend).x1 / fig.bbox.width <= max_right:
            return
        artist.set_fontsize(artist.get_fontsize() - 0.5)


# The panel gives a source its half of a narrow column. Two spliced sources
# joined by their full names shrink past readable, and the part that carries
# the meaning — which dataset, not which agency — is the tail.
_SOURCE_SHORT = {
    "NOAA NCEI DEM global mosaic": "NCEI global mosaic",
    "NOAA NCEI DEM all": "NCEI DEM all",
    "Copernicus GLO-30": "GLO-30",
    "GMRT": "GMRT",
}


def _source_label(names) -> str:
    return " + ".join(_SOURCE_SHORT.get(n, n) for n in (names or [])) or "—"


def _res_label(res) -> str:
    """Cell size as one value, or as the range a spliced surface spans."""
    if not res:
        return "—"
    lo, hi = res.get("min"), res.get("max")
    if lo is None or hi is None:
        return "—"
    return f"{lo:.0f} m" if abs(hi - lo) < 1.0 else f"{lo:.0f}–{hi:.0f} m"


def _footer(fig, x, y, parts, max_right=0.955, fontsize=9.0, leading=0.026):
    """Lay the disclaimer and its warnings out as up to two measured lines.

    Packing by character count mis-fits the moment a source name or a sample
    count changes width, and shrinking a single long line to hold everything
    drops it under the readable floor. So the parts are measured and wrapped,
    and anything past the first line goes on the second and is shrunk to fit
    rather than dropped — a warning that is not shown is worse than a small one.
    """
    sep = "   ·   "
    try:
        rend = fig.canvas.get_renderer()
    except AttributeError:                                     # not yet drawn
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()

    probe = fig.text(x, y, "", fontsize=fontsize)

    def fits(text: str) -> bool:
        probe.set_text(text)
        return probe.get_window_extent(renderer=rend).x1 / fig.bbox.width <= max_right

    head, rest = "", []
    for i, p in enumerate(parts):
        cand = p if not head else head + sep + p
        if head and not fits(cand):
            rest = list(parts[i:])
            break
        head = cand
    probe.remove()

    # Stacked downward from y, not upward: the space above the footer belongs
    # to the axis label, and the space below it is empty.
    lines = [head] + ([sep.join(rest)] if rest else [])
    for i, line in enumerate(lines):
        t = fig.text(x, y - i * leading, line, fontsize=fontsize,
                     color='#B8C0CC', ha='left', va='center')
        _fit_text(fig, t, max_right)


def _grid_mesh(transform, shape):
    """Cell-centre lon/lat meshes for contouring, from the raster transform."""
    height, width = shape
    lons = transform.c + (np.arange(width) + 0.5) * transform.a
    lats = transform.f + (np.arange(height) + 0.5) * transform.e
    return np.meshgrid(lons, lats)


def _note_sources(meta):
    """Register what actually drew, for the banner's source chip."""
    try:
        import fb_banner
        for src in (meta.get("sources") or [meta.get("source") or "NOAA NCEI DEM"]):
            fb_banner.note_source(src)
    except Exception:                                          # noqa: BLE001
        pass


# ===========================================================================
# AREA PRODUCTS — depth / slope / ruggedness
# ===========================================================================
def render_area(product, bbox, label, output, max_px=512, contours=True,
                warnings=None, marker=None, extra_bits=None, show_land=True):
    """Fill an area with elevation, slope or ruggedness, over depth contours.

    show_land keeps the topographic half of a slope or ruggedness map, on its
    own ramp beside the seabed's. Pass it off for a seabed-only product.
    """
    import matplotlib
    matplotlib.use('Agg')
    import cartopy.crs as ccrs

    warnings = list(warnings or [])
    sc = _scaffold()
    w, s, e, n = bbox

    arr, transform, meta = bathy_src.fetch_grid((w, s, e, n), max_px=max_px)
    _note_sources(meta)
    gw, gs, ge, gn = meta["bbox"]

    stats = bathy_terr.area_summary(arr, transform, meta)
    if product == "slope":
        values, kind = bathy_terr.slope_aspect(arr, transform)[0], "slope"
    elif product == "rugged":
        values, kind = bathy_terr.vrm(arr, transform), "rugged"
    else:
        values, kind = arr, "depth"
    # A derivative on land is the shape of the topography, not of the seabed.
    # It used to be discarded outright — with land at 405 m it was a smear of a
    # coastline wearing the seabed's colours. Now that land arrives at 30 m it
    # is a real measurement, so it is kept, but on its OWN ramp and its own
    # scale: see bathy_terr.land_ramp_norm for why sharing one is not an option.
    land_values = None
    if product in ("slope", "rugged"):
        wet = np.isfinite(arr) & (arr < 0)
        dry = np.isfinite(arr) & (arr >= 0)
        if show_land and np.any(dry):
            land_values = np.where(dry, values, np.nan)
        values = np.where(wet, values, np.nan)
        if not np.any(np.isfinite(values)) and land_values is None:
            raise bathy_src.SourceError(
                f"the {product} product needs water in the box, and every cell "
                "here is at or above sea level")

    has_water = bool(np.any(np.isfinite(values)))
    cmap = norm = None
    cbar_label = ""
    if has_water:
        cmap, norm, cbar_label = bathy_terr.ramp_norm(values, kind)

    fig, ax, geom = sc['ocean_figure']([gw, ge, gs, gn])
    im = None
    if has_water:
        im = ax.imshow(np.ma.masked_invalid(values), extent=(gw, ge, gs, gn),
                       origin='upper', transform=ccrs.PlateCarree(), cmap=cmap,
                       norm=norm, interpolation='bilinear', zorder=2)
    im_land = None
    if land_values is not None and np.any(np.isfinite(land_values)):
        lcmap, lnorm, land_label = bathy_terr.land_ramp_norm(land_values, kind)
        # Provenance rides on the bar, not in the banner. The banner is one
        # line already carrying sources, grid, disclaimer and the plotted-at
        # stamp, and a caveat long enough to be useful pushes the timestamp
        # off the end. A reader checking what the warm ramp means is looking
        # at the warm ramp.
        land_label += (" · GLO-30 30 m" if meta.get("land_refined_cells")
                       else " · coarse mosaic")
        # Nearest, not bilinear, for the land layer: interpolating across the
        # NaN boundary at the coast bleeds the warm ramp a cell or two out over
        # the water and draws a halo the two-ramp split exists to avoid.
        im_land = ax.imshow(np.ma.masked_invalid(land_values), extent=(gw, ge, gs, gn),
                            origin='upper', transform=ccrs.PlateCarree(), cmap=lcmap,
                            norm=lnorm, interpolation='nearest', zorder=2.1)

    # Depth contours ride on every product, not just `depth`: on a slope or
    # ruggedness map they are the reference frame that says which feature you
    # are looking at.
    if contours:
        # Contour the WATER only. Levels taken from the full grid put lines
        # across the hills behind the beach and drop stray "0"/"500" labels on
        # land, which on a seabed map read as depths that are not there.
        wet = np.where(np.isfinite(arr) & (arr < 0), arr, np.nan)
        field = wet if np.any(np.isfinite(wet)) else arr
        levels = bathy_terr.nice_levels(field)
        if levels:
            lon2d, lat2d = _grid_mesh(transform, arr.shape)
            cs = ax.contour(lon2d, lat2d, np.ma.masked_invalid(field), levels=levels,
                            colors='#DDE6F0', linewidths=0.6, alpha=0.85,
                            transform=ccrs.PlateCarree(), zorder=3)
            try:
                lbls = ax.clabel(cs, fmt=lambda v: f"{abs(v):.0f}", fontsize=7,
                                 inline=True)
                for t in lbls:
                    t.set_color('white')
                    t.set_path_effects(sc['text_outline'])
            except Exception:                                  # noqa: BLE001
                # unlabellable contours are not worth failing over: the lines
                # still draw, so this is polish, not a lost layer
                fb_softfail.note_cosmetic_current('contour labels (area)')

    _draw_frame(ax, sc)

    if marker is not None:
        mlat, mlon, mtext = marker
        ax.plot(mlon, mlat, marker='o', markersize=11, markerfacecolor='none',
                markeredgecolor='#FFFFFF', markeredgewidth=2.2,
                transform=ccrs.PlateCarree(), zorder=8)
        ax.plot(mlon, mlat, marker='+', markersize=16, color=sc['accent'],
                markeredgewidth=1.6, transform=ccrs.PlateCarree(), zorder=8.1)
        if mtext:
            ax.annotate(mtext, xy=(mlon, mlat), xycoords=ccrs.PlateCarree()._as_mpl_transform(ax),
                        xytext=(14, 14), textcoords='offset points', color='white',
                        fontsize=11, fontweight='bold', zorder=9,
                        path_effects=sc['text_outline'])

    # One bar fills the left half; two split it, because the stats panel owns
    # everything from 0.545 rightward and a bar that overruns it collides.
    if im is not None and im_land is not None:
        sc['glass_cbar'](fig, geom, im, 0.0, 0.225, cbar_label, extend='neither')
        sc['glass_cbar'](fig, geom, im_land, 0.275, 0.225, land_label, extend='neither')
    elif im is not None:
        sc['glass_cbar'](fig, geom, im, 0.0, 0.50, cbar_label, extend='neither')
    elif im_land is not None:
        sc['glass_cbar'](fig, geom, im_land, 0.0, 0.50, land_label, extend='neither')

    depth = stats.get("depth_m") or {}
    slope_s = stats.get("slope_deg") or {}
    vrm_s = stats.get("vrm") or {}
    cell = stats.get("cell_size_m") or {}
    cell_m = (cell.get("x_min", 0) + cell.get("x_max", 0)) / 2.0 if cell else None
    wfrac = stats.get("water_fraction")
    items = [
        ("Depth range", f"{_num(depth.get('min'), '', 0)}–{_num(depth.get('max'), ' m', 0)}"),
        ("Mean depth", _num(stats.get("mean_depth_m") or depth.get("mean"), " m", 0)),
        ("Area", _num(stats.get("area_km2"), " km²", 0)),
        ("Water", f"{wfrac * 100:.0f}%" if wfrac is not None else "—"),
        ("Water volume", _num(stats.get("water_volume_km3"), " km³", 1)),
        ("Mean slope", _num(slope_s.get("mean"), "°", 2)),
        ("Mean VRM", _num(vrm_s.get("mean"), "", 4)),
        ("Cell size", _num(cell_m, " m", 0)),
    ]
    # area_summary reports the seabed, which is the right default for a seabed
    # product. When the land layer is drawn its own mean belongs beside it,
    # or the panel describes half of what is on the map.
    if im_land is not None:
        lv = land_values[np.isfinite(land_values)]
        items.append(("Mean land slope", _num(float(lv.mean()), "°", 2))
                     if product == "slope" else
                     ("Mean land VRM", _num(float(lv.mean()), "", 4)))
    _stats_panel(fig, geom, sc, items, x_frac=0.545, w_frac=0.455)

    # Logged, deliberately NOT banner-ed. The banner already carries sources,
    # grid, disclaimer and the plotted-at stamp, and it is full: a fourth bit
    # of any length pushes the timestamp off the end. This caveat has a better
    # home on the land colorbar's own title, so the banner keeps the stamp.
    log_only = (["Land and seabed are scaled separately; see each colorbar."]
                if im_land is not None else [])

    # meta["sources"], not meta["source"]: where land has been spliced the grid
    # holds two datasets, and a banner naming only the mosaic would credit the
    # coarse source for detail it did not supply.
    bits = [_source_label(meta.get("sources") or [meta["source"]]),
            f"{meta['width']}×{meta['height']} grid · ~{_num(cell_m, ' m', 0)} cells",
            DISCLAIMER]
    bits.extend(extra_bits or [])
    nodata = meta.get("nodata_fraction") or 0.0
    if nodata > 0.01:
        warnings.append(f"{nodata * 100:.0f}% of the box has no data; statistics "
                        "cover only the cells that do.")
    for line in warnings:
        log.warning(line)
        bits.append(line)
    for line in log_only:
        log.warning(line)

    title = f"{TITLES[product]} — {label}"
    return sc['finish'](fig, ax, geom, title, bits, output)


# ===========================================================================
# PROFILE — depth cross-section along a route
# ===========================================================================
def render_profile(coords, label, output, samples=200, warnings=None):
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    from matplotlib.patches import FancyBboxPatch
    from forecast_meteogram import (GLASS_ACCENT, GLASS_FILL, FIG_BG_COLOR,
                                    TEXT_OUTLINE, draw_frostbyte_header)
    try:
        from fb_watermark import draw_dynamic_background
    except Exception:                                          # noqa: BLE001
        draw_dynamic_background = None

    warnings = list(warnings or [])
    prof = bathy_src.profile(coords, samples=samples)
    for src in prof.get("sources") or []:
        try:
            import fb_banner
            fb_banner.note_source(src)
        except Exception:                                      # noqa: BLE001
            pass

    dist_km = np.asarray(prof["distance_m"], dtype=float) / 1000.0
    elev = np.array([s["elevation_m"] if s["elevation_m"] is not None else np.nan
                     for s in prof["samples"]], dtype=float)
    if not np.any(np.isfinite(elev)):
        raise bathy_src.SourceError("no source had data anywhere along this route")

    water = np.where(np.isfinite(elev) & (elev < 0), elev, np.nan)
    land = np.where(np.isfinite(elev) & (elev >= 0), elev, np.nan)
    finite = elev[np.isfinite(elev)]
    lo, hi = float(np.min(finite)), float(np.max(finite))
    pad = max((hi - lo) * 0.12, 5.0)
    floor = lo - pad
    ceiling = max(hi + pad, pad)

    # Chart left, sidebar right. The route inset and the statistics both live
    # on the figure background in that sidebar rather than floating over the
    # cross-section: an inset in the upper-right corner of the axes sits
    # exactly where a track that climbs to a shoreline puts its land, so it
    # covered the data it was meant to explain.
    fig = plt.figure(figsize=(16, 9), facecolor=FIG_BG_COLOR)
    CHART = [0.060, 0.145, 0.615, 0.715]        # x0, y0, w, h
    SIDE_X, SIDE_W = 0.725, 0.245               # sidebar column
    ax = fig.add_axes(CHART)
    ax.set_facecolor('#2B2B2B')

    # Seabed as a solid mass under the curve, water column above it to sea
    # level, land in the ramp's warm hue — the ramp's own colours, so a profile
    # and a map of the same place read as one product.
    #
    # The seabed takes the ramp's DEEPEST stop and the water a translucent
    # shallow one, in that order: a mid-ramp seabed under 28%-alpha water
    # composited DARKER than the rock it sat on, which reads inside-out — the
    # solid ground has to be the darkest thing on the chart.
    stops = {s['pos']: s['color'] for s in bathy_terr.colour_stops("depth")}
    deep_c, shallow_c, land_c = "#04222B", "#0099B6", "#BC8800"
    ax.fill_between(dist_km, floor, np.where(np.isfinite(elev), elev, floor),
                    color=deep_c, zorder=2)
    ax.fill_between(dist_km, water, 0.0, where=np.isfinite(water), color=shallow_c,
                    alpha=0.45, zorder=2.2, interpolate=True)
    ax.fill_between(dist_km, 0.0, land, where=np.isfinite(land), color=land_c,
                    alpha=0.85, zorder=2.4, interpolate=True)
    ax.plot(dist_km, elev, color='#E8F4FF', linewidth=1.6, zorder=3.2,
            path_effects=TEXT_OUTLINE)
    # Sea level is the one line on this chart that is not data — the neutral
    # slate from the ramp's midpoint, so it reads as a datum, not a series.
    #
    # Only when it is actually in view. A track that stays entirely on land, or
    # entirely in deep water, has a y-range that excludes zero: axhline then
    # draws nothing, but the label is placed in DATA coordinates and matplotlib
    # does not clip Text to the axes, so it escaped the plot and landed on the
    # footer. All-land profiles were rare while land was a 405 m smear and are
    # ordinary now, which is how this surfaced.
    if floor <= 0.0 <= ceiling:
        ax.axhline(0.0, color=stops.get(0.50, '#7A8397'), linewidth=1.6,
                   linestyle=(0, (6, 3)), zorder=3.4)
        ax.text(dist_km[-1], 0.0, "  sea level", color='#B8C0CC', fontsize=9,
                va='center', ha='left', fontweight='bold', zorder=3.5)

    # Deepest sample, called out — the number a profile is usually run to find.
    if np.any(np.isfinite(water)):
        i = int(np.nanargmin(water))
        ax.plot(dist_km[i], elev[i], marker='v', markersize=10, color='#FFFFFF',
                markeredgecolor='black', zorder=4)
        # Anchor the callout so it cannot cross the frame. The deepest sample
        # is very often the FIRST or LAST one — a track run off the shelf ends
        # at its deepest point — and a centred label there hangs half its width
        # outside the axes.
        span = max(float(dist_km[-1] - dist_km[0]), 1e-9)
        frac = float(dist_km[i] - dist_km[0]) / span
        ha, dx = (('right', -8) if frac > 0.85 else
                  ('left', 8) if frac < 0.15 else ('center', 0))
        ax.annotate(f"deepest {abs(elev[i]):,.0f} m\n{dist_km[i]:,.1f} km along",
                    xy=(dist_km[i], elev[i]), xytext=(dx, -34),
                    textcoords='offset points', ha=ha, color='white',
                    fontsize=10, fontweight='bold', zorder=4.2,
                    path_effects=TEXT_OUTLINE)

    ax.set_xlim(float(dist_km[0]), float(dist_km[-1]))
    ax.set_ylim(floor, ceiling)
    ax.set_xlabel("Distance along track (km)", fontsize=12, fontweight='bold',
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.set_ylabel("Elevation (m — negative is depth)", fontsize=12,
                  fontweight='bold', color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.tick_params(colors='white', labelsize=10)
    for t in ax.get_xticklabels() + ax.get_yticklabels():
        t.set_path_effects(TEXT_OUTLINE)
    ax.grid(True, color='#54606E', alpha=0.45, linewidth=0.6, linestyle=(0, (4, 4)))
    for spine in ax.spines.values():
        spine.set_color(GLASS_ACCENT)
        spine.set_linewidth(1.4)

    # Inset: where on Earth this cut was taken. A cross-section with no plan
    # view is unreadable to anyone who did not choose the route.
    # Top of the sidebar, its top edge level with the chart's.
    axm = fig.add_axes([SIDE_X, CHART[1] + CHART[3] - 0.260, SIDE_W, 0.260],
                       projection=ccrs.PlateCarree())
    lons = [c[0] for c in coords]
    lats = [c[1] for c in coords]
    mpad = max(max(lons) - min(lons), max(lats) - min(lats), 0.4) * 0.55
    axm.set_extent([min(lons) - mpad, max(lons) + mpad,
                    min(lats) - mpad, max(lats) + mpad], crs=ccrs.PlateCarree())
    axm.set_facecolor('#1a2733')
    axm.add_feature(cfeature.LAND.with_scale('50m'), facecolor='#232a33', zorder=1)
    axm.add_feature(cfeature.COASTLINE.with_scale('50m'), edgecolor=GLASS_ACCENT,
                    linewidth=0.8, zorder=2)
    track_lon = [p[0] for p in prof["points"]]
    track_lat = [p[1] for p in prof["points"]]
    axm.plot(track_lon, track_lat, color='#FFFFFF', linewidth=2.0,
             transform=ccrs.PlateCarree(), zorder=3, path_effects=TEXT_OUTLINE)
    axm.plot(track_lon[0], track_lat[0], marker='o', markersize=5, color='#41E4FF',
             transform=ccrs.PlateCarree(), zorder=4)
    axm.plot(track_lon[-1], track_lat[-1], marker='s', markersize=5, color='#E7B34D',
             transform=ccrs.PlateCarree(), zorder=4)
    axm.set_title("Route", color='white', fontsize=9, fontweight='bold',
                  path_effects=TEXT_OUTLINE, pad=3)
    for spine in axm.spines.values():
        spine.set_edgecolor(GLASS_ACCENT)
        spine.set_linewidth(1.2)

    summary = {
        "length_km": prof["total_m"] / 1000.0,
        "spacing_m": prof["spacing_m"],
        "land": int(np.sum(np.isfinite(land))),
        "missing": int(np.sum(~np.isfinite(elev))),
    }
    wvals = -water[np.isfinite(water)]
    items = [
        ("Track length", _num(summary["length_km"], " km", 1)),
        ("Samples", f"{len(elev)} · {_num(summary['spacing_m'], ' m', 0)} apart"),
        ("Min depth", _num(float(np.min(wvals)) if wvals.size else None, " m", 0)),
        ("Mean depth", _num(float(np.mean(wvals)) if wvals.size else None, " m", 0)),
        ("Max depth", _num(float(np.max(wvals)) if wvals.size else None, " m", 0)),
        ("On land", _plural(summary['land'], "sample") if summary['land'] else "none"),
        ("No data", _plural(summary['missing'], "sample") if summary['missing'] else "none"),
        ("Cell size", _res_label(prof.get("resolution_m"))),
        ("Source", _source_label(prof.get("sources"))),
    ]
    # Same glass panel as the maps, positioned in figure fractions here because
    # a chart has no map-axes geometry to hang it off. It fills the sidebar
    # under the route inset, bottom edge level with the chart's.
    px, pw = SIDE_X, SIDE_W
    py = CHART[1]
    ph = (axm.get_position().y0 - 0.030) - py
    fig.add_artist(FancyBboxPatch((px, py), pw, ph,
                   boxstyle="round,pad=0,rounding_size=0.012",
                   transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.85,
                   edgecolor=GLASS_ACCENT, linewidth=1.5, zorder=8,
                   mutation_aspect=0.5))
    # Two columns in a tall narrow panel, where the old full-width strip used
    # four. Offsets are fractions of the row, not fixed figure distances —
    # those were tuned to one panel height and silently overlap at another.
    cols = 2
    rows = math.ceil(len(items) / cols)
    cell_w = (pw - 0.028) / cols
    cell_h = (ph - 0.024) / rows
    for i, (k, v) in enumerate(items):
        col, row = i % cols, i // cols
        cx = px + 0.014 + col * cell_w
        top = py + ph - 0.012 - row * cell_h
        fig.text(cx, top - 0.32 * cell_h, str(k).upper(), fontsize=7.5,
                 color='#9AA0A6', ha='left', va='center', fontweight='bold',
                 zorder=9)
        tv = fig.text(cx, top - 0.70 * cell_h, str(v), fontsize=10, color='white',
                      ha='left', va='center', fontweight='bold', zorder=9,
                      path_effects=TEXT_OUTLINE)
        # Keep every value inside its own column, so nothing crosses the glass
        # border or collides with the column beside it.
        _fit_text(fig, tv, cx + cell_w - 0.008)

    if prof.get("oversampled"):
        n_over = prof.get("oversampled_samples") or len(elev)
        where = (f"under {n_over} of {len(elev)} samples"
                 if n_over < len(elev) else "along the whole track")
        warnings.append(
            f"Sample spacing ({prof['spacing_m']:.0f} m) is finer than the source "
            f"grid {where}, so the curve is smoother than the real data there.")
    if summary["land"]:
        warnings.append(f"{summary['land']} of {len(elev)} samples are on land; "
                        "the track crosses a shoreline.")
    # The seabed disclaimer says nothing about land, and spliced land is a
    # SURFACE model — over a port or a canopy the curve is the top of what is
    # standing there, not the ground.
    if prof.get("refined_samples"):
        warnings.append(
            f"Land is Copernicus GLO-30 at 30 m ({prof['refined_samples']} samples), "
            "a surface model — buildings and canopy are in the heights.")
    if prof.get("promoted_samples"):
        warnings.append(
            f"{prof['promoted_samples']} samples the coarse grid called water are dry "
            "land at 30 m.")
    if prof.get("waterline_samples"):
        warnings.append(
            f"{prof['waterline_samples']} shoreline samples sit where the coarse cell "
            "straddles the coast; they are drawn at sea level, not at its average.")

    _footer(fig, 0.060, 0.070, [DISCLAIMER] + warnings)
    for line in warnings:
        log.warning(line)

    title = f"{TITLES['profile']} — {label}"
    # Mirror what the map path's _finish does with the banner: a chart with a
    # bare title would be the only bathymetry product not naming its source and
    # its disclaimer in the header band.
    # One joined short label, not one bit per source: a spliced profile names
    # two datasets, and their full titles pushed the plotted-at stamp off the
    # end of the banner.
    sub_bits = [_source_label(prof.get("sources")),
                f"{len(elev)} samples · {_num(prof['spacing_m'], ' m', 0)} apart",
                DISCLAIMER]
    try:
        import fb_banner
        banner_on = fb_banner.banner_enabled()
    except Exception:                                          # noqa: BLE001
        banner_on = False
    if banner_on:
        from datetime import datetime, timezone
        _now, _utc = datetime.now(), datetime.now(timezone.utc)
        sub_bits.append(f"Plotted {_utc:%d/%H%MZ} ({_now:%I:%M %p %a %b %d %Y})")
        fb_banner.draw_top_banner(fig, title, '   ·   '.join(sub_bits), split=False)
    else:
        draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.925,
                              badge_size=0.062, badge_align='center')
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)

    return _save_chart(fig, output)


def _save_chart(fig, output_path):
    """Timestamped save for the chart products, matching the map path's naming
    so both land in the same dated set in Documents/FrostByte."""
    import matplotlib.pyplot as plt
    from datetime import datetime, timezone

    os.makedirs(os.path.dirname(output_path) or '.', exist_ok=True)
    base, ext = os.path.splitext(output_path)
    ext = ext or '.png'
    final = f"{base}_{datetime.now(timezone.utc):%Y_%m_%d_%H%MZ}{ext}"
    plt.savefig(final, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


# ===========================================================================
# POINT — one spot depth, with its cross-check
# ===========================================================================
def render_point(lat, lon, label, output, span=POINT_SPAN, max_px=384,
                 cross_check=True, warnings=None):
    warnings = list(warnings or [])
    res = bathy_src.point(lat, lon, cross_check=cross_check)
    elev = res.get("elevation_m")
    bits = []

    if elev is None:
        raise bathy_src.SourceError(
            f"no source has data at {bathy_loc.fmt_point(lat, lon)}")
    bits.append(_depth_word(elev))
    if res.get("resolution_m"):
        bits.append(f"answered from a ~{res['resolution_m']:,.0f} m cell")

    xc = res.get("cross_check")
    if xc:
        try:
            import fb_banner
            fb_banner.note_source("GMRT")
        except Exception:                                      # noqa: BLE001
            pass
        other = xc.get("elevation_m")
        if xc.get("disagrees"):
            warnings.append(
                f"GMRT cross-check disagrees: {_depth_word(other)} against this "
                f"map's {_depth_word(elev)}. Two datasets this far apart means "
                "the surveys here are sparse — treat the number as indicative.")
        elif other is not None:
            bits.append(f"GMRT cross-check agrees within "
                        f"{abs(other - elev):,.0f} m")

    marker_text = (f"{abs(elev):,.0f} m {'above sea level' if elev >= 0 else 'deep'}")
    return render_area("depth", _box_around(lat, lon, span),
                       label, output, max_px=max_px, contours=True,
                       warnings=warnings, marker=(lat, lon, marker_text),
                       extra_bits=bits)


# ===========================================================================
# CLI
# ===========================================================================
def build(args):
    warnings = []
    # `point` zooms tighter than the area products by default — its subject is
    # one location, not the shelf around it — but an explicit --span still wins.
    if args.span is None:
        args.span = POINT_SPAN if args.product == "point" else DEFAULT_SPAN
    res = _resolve(args, warnings)
    label = res.label
    log.info("Location: %s  (%s)", label, res.how)

    if args.product == "profile":
        if res.kind == bathy_loc.KIND_LINE:
            coords = _coords_of(res.geometry)
        elif res.kind == bathy_loc.KIND_AREA:
            # A box has no route in it. Refusing is better than inventing a
            # diagonal the user did not ask for and would not recognise.
            raise ValueError(
                "a profile needs a route, not an area — give --route, a "
                "@track.gpx/.kml/.csv, or a GeoJSON LineString")
        else:
            raise ValueError(
                "a profile needs at least two waypoints; --location resolved to "
                "a single point. Use --route \"lat,lon lat,lon\".")
        return render_profile(coords, label, args.out, samples=args.samples,
                              warnings=warnings)

    if args.product == "point":
        pts = _coords_of(res.geometry)
        if res.kind != bathy_loc.KIND_POINT:
            w, s, e, n = _bbox_of(res.geometry)
            pts = [[(w + e) / 2.0, (s + n) / 2.0]]
            warnings.append("Location covers an area; the spot depth is taken at "
                            "its center.")
        lon, lat = pts[0]
        return render_point(lat, lon, label, args.out, span=args.span,
                            max_px=min(args.max_px, 512),
                            cross_check=not args.no_cross_check,
                            warnings=warnings)

    # area products
    if res.kind == bathy_loc.KIND_POINT:
        lon, lat = _coords_of(res.geometry)[0]
        bbox = _box_around(lat, lon, args.span)
        warnings.append(f"Location is a single point; showing a {args.span:g}° "
                        "box around it.")
    else:
        bbox = _bbox_of(res.geometry)
        if res.kind == bathy_loc.KIND_LINE:
            bbox = _pad_route(bbox)
            warnings.append("Location is a route; showing the area it crosses.")
    bbox = _sane_box(bbox, warnings)
    return render_area(args.product, bbox, label, args.out, max_px=args.max_px,
                       contours=not args.no_contours, warnings=warnings,
                       show_land=not args.no_land)


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte bathymetry — seabed depth maps, profiles and "
                    "area statistics from NOAA NCEI. Referenced to MSL, not a "
                    "chart datum — not for navigation.")
    p.add_argument("product", choices=PRODUCTS)
    p.add_argument("out", nargs="?", default=None, help="output PNG path")
    p.add_argument("--location", "-l", default=None,
                   help="free text: coords, place name, bbox:, utm:, plus code, "
                        "@file, or GeoJSON")
    p.add_argument("--extent", nargs=4, type=float, metavar=("W", "E", "S", "N"),
                   help="explicit lon/lat box (overrides --location)")
    p.add_argument("--route", default=None,
                   help='profile waypoints, lat,lon pairs: "36.6,-122.0 36.8,-122.6"')
    p.add_argument("--span", type=float, default=None,
                   help=f"box size in degrees when a point is given (default "
                        f"{DEFAULT_SPAN}, or {POINT_SPAN} for the point product)")
    p.add_argument("--max-px", type=int, default=512, dest="max_px",
                   help="grid budget per side, 16-1024 (default 512)")
    p.add_argument("--samples", type=int, default=200,
                   help="profile sample count (default 200)")
    p.add_argument("--no-contours", action="store_true")
    p.add_argument("--no-land", action="store_true",
                   help="slope/rugged: drop the topographic layer and map the "
                        "seabed alone, as these products did before land "
                        "arrived at 30 m")
    p.add_argument("--no-cross-check", action="store_true",
                   help="skip the GMRT second opinion on a point")
    args = p.parse_args(argv)
    args.out = args.out or _default_out(args.product)

    try:
        build(args)
    except (bathy_loc.LocationError, bathy_src.SourceError, ValueError) as exc:
        # Honest exit code: the GUI shows the job as failed instead of printing
        # a success line over a product that was never drawn.
        log.error("%s", exc)
        print(f"❌ {exc}")
        return 2
    except Exception as exc:                                   # noqa: BLE001
        log.exception("bathymetry render failed")
        print(f"❌ {type(exc).__name__}: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
