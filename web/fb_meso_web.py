#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte mesoanalysis, served as DATA rather than as a picture.

Why this exists, and why it is not another PNG
----------------------------------------------
Every other mesoanalysis surface in this app ends the same way: matplotlib
rasterizes a figure and you look at the pixels. That is the right answer for a
regional chart, and it is measurably the WRONG one for a global frame.

Timed on a world 300 mb analysis (2026-08-24):

    computing the blended global field .......  2.5 min
    matplotlib rasterizing it ................ 17+ min, never finished

The meteorology was never the expensive part. Turning it into pixels was --
56 jet axes each integrated and stroked across a 360-degree canvas. And every
one of those minutes buys a picture that cannot be panned, zoomed or queried
without paying them again.

So this module does the other thing. The engine's own blended grid goes ON THE
WIRE, the browser draws it, and panning is a canvas transform instead of a
re-render. The same jet axes that cost seventeen minutes to rasterize are a
few hundred polyline vertices here.

What stays in Python, and why
-----------------------------
All of it except the drawing. The jet classification, the STJ/PFJ thermal
gates, the gradient-wind scaling, the superposition test -- that is real
meteorology with real thresholds, it is tested, and it has no business being
reimplemented in JavaScript where it would drift out of step with the charts.
Python computes and hands over GEOMETRY; the page draws geometry. That split
is the whole design.

This is the opposite call from fb_field_web, and deliberately: a cross-section
is thousands of filled polygons matplotlib already places correctly, so that
module bakes the FIGURE in and puts data behind it. A global scalar field is
one array and a colormap -- the browser does that better, and gets free
pan/zoom for it.

Wire format
-----------
Grids go as base64 bytes, not JSON numbers: a 0.5-degree world grid is 720x341
= 245k cells, which is ~1.5 MB as JSON text and 245 KB as uint8. Each field
carries its own linear scale back to physical units.

    fb_meso_web.emit(out_dir, "meso_global_wind300", grid_x, grid_y,
                     u, v, meta={...}, axes=[...])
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

import base64
import json
import os

import numpy as np

import fb_web_assets

TEMPLATE = os.path.join(fb_web_assets.WEB_DIR, "meso_globe.html")
PLACEHOLDER = "__FB_MESO_DATA__"
# refresh_pages leaves this in a cache root it has swept: the viewer it swept to.
SWEPT_STAMP = ".viewer_swept"

# The engine's isotach fill for the wind charts (weather_maps passes 'cool'
# to run_upper_air_pipeline) and the floor jet_fill_levels starts its ladder
# at. Named here because the viewer's ramp is built FROM them at emit time —
# a hand-copied ramp in the template is how the web map stopped looking like
# the charts in the first place.
WIND_CMAP = "cool"
WIND_FILL_FLOOR_KT = 20.0

# Chrome fallbacks, mirroring frostbyte_gui's _BRAND_FALLBACK so a missing
# theme file styles the viewer exactly as it styles the app.
_THEME_FALLBACK = {
    "terminal_bg": "#0B0D12", "surface": "#1C1F28", "text": "#E6E9F0",
    "text_muted": "#9AA3B4", "cyan": "#1FC4E8", "cyan_bright": "#41E4FF",
    "border": "#2C3242",
}


def theme():
    """The viewer's colors, from the SAME two places the rest of the suite
    gets its look: frostbyte_theme.json (the chrome — background, text,
    accents; its own header says every color the GUI uses lives there) and
    the charts' isotach colormap. Baked per emit, so editing the theme JSON
    restyles the next map the way it restyles the app."""
    tokens = {}
    try:
        p = os.path.join(_fb_sources.ROOT,
                         "frostbyte_theme.json")
        with open(p, encoding="utf-8") as fh:
            tokens = dict(json.load(fh).get("FrostByte", {}))
    except Exception:                                          # noqa: BLE001
        pass                       # fallback below styles it like the app

    def tok(name):
        return tokens.get(name) or _THEME_FALLBACK[name]

    # The charts' own fill, sampled densely enough that the viewer's linear
    # interpolation between stops cannot drift visibly from the real map.
    from matplotlib import colormaps
    cm = colormaps[WIND_CMAP]
    ramp = [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, 24)]
    return {
        "bg": tok("terminal_bg"),
        "surface": tok("surface"),
        "text": tok("text"),
        "muted": tok("text_muted"),
        "accent": tok("cyan"),
        "accent_bright": tok("cyan_bright"),
        "border": tok("border"),
        "ramp": ramp,
        "floor_kt": WIND_FILL_FLOOR_KT,
    }

# Detail density for a rendered map tile, in pixels per degree of
# longitude. The whole file is base64 inside one self-contained page (see
# fb_web_assets: no sidecars, no CDN), so this is the knob that decides
# whether a 29-tile stitch is a few megabytes or fifty. Measured on the
# real CONUS chart: 12 -> ~3.9 MB for 29 tiles, 8 -> ~1.9 MB, 6 -> ~1.1 MB.
TILE_PX_PER_DEG = 8

# Wire resolution. The display grid is 0.25 deg on a global frame; halving it
# for the wire quarters the payload and is still finer than the eye resolves
# at world scale -- and unlike the raster path, zooming in re-reads THIS array
# rather than asking the engine for another render.
WIRE_STEP_DEG = 0.5


def _quantize(arr, lo=None, hi=None):
    """A float field as uint8 plus the scale that undoes it.

    uint8 is not a precision compromise anyone will see here: a 0-250 kt wind
    field lands under a knot per step, which is finer than the contour
    interval any of these products draw. NaN maps to 0 and is carried as a
    separate mask, because 'no data' and 'the low end of the range' must not
    become the same byte."""
    a = np.asarray(arr, dtype="float64")
    good = np.isfinite(a)
    if not good.any():
        return None
    lo = float(np.nanmin(a)) if lo is None else float(lo)
    hi = float(np.nanmax(a)) if hi is None else float(hi)
    if hi <= lo:
        hi = lo + 1.0
    q = np.zeros(a.shape, dtype="uint8")
    q[good] = np.clip(
        np.rint((a[good] - lo) / (hi - lo) * 254.0) + 1.0, 1, 255
    ).astype("uint8")
    return {"b64": base64.b64encode(q.tobytes()).decode("ascii"),
            "lo": round(lo, 4), "hi": round(hi, 4),
            "w": int(a.shape[1]), "h": int(a.shape[0])}


def _thin(grid_x, grid_y, step_deg):
    """Row/column stride that gets the display grid to ~`step_deg`."""
    dx = abs(float(grid_x[0, 1] - grid_x[0, 0]))
    dy = abs(float(grid_y[1, 0] - grid_y[0, 0]))
    return (max(1, int(round(step_deg / max(dx, 1e-9)))),
            max(1, int(round(step_deg / max(dy, 1e-9)))))


def tile(grid_x, grid_y, u, v, name="", source="", axes=None, cores=None,
         hgt_lines=None, streaks=None, field=None, fmeta=None, marks=None,
         hgt_unit="dam", centers=None, obs=None, step_deg=None,
         tlines=None, box=None, box_meta=None, box_time=None,
         pcp=None, pcp_meta=None, topo=None, topo_meta=None,
         iso=None, iso_unit="", iso_step=None, swax=None,
         trails=None, amlabels=None, jmax=None, gauges=None,
         gauges_meta=None):
    """One product as a TILE: its own field on its own extent, with the model
    that drew it named on it.

    A tile per region rather than one global field, because the regions are
    not slices of one analysis -- CONUS is RAP with the NAM 3 km nest, Europe
    is GFS+ICON-EU, each basin its own adapter. Stitching those is the point:
    the map shows what FrostByte actually drew for each part of the world, not
    a single coarse field pretending to be all of them.

    `axes` and `cores` ride ALONG with the tile that produced them, so a
    region's jet analysis cannot end up drawn over a region that did not run.
    """
    # A REGIONAL INSET ships finer than the world: the base tile keeps the
    # 0.5° wire (a planet the eye reads at synoptic scale), an inset passes
    # the step its own blend earned — 0.1° where the NAM nest / ICON-EU
    # actually landed — and zooming in reads the finer tile because the
    # viewer samples smallest-tile-first.
    sx, sy = _thin(grid_x, grid_y, step_deg or WIRE_STEP_DEG)
    gx = np.asarray(grid_x)[::sy, ::sx]
    gy = np.asarray(grid_y)[::sy, ::sx]
    # u/v are OPTIONAL: a thermodynamic product (CAPE, PWAT, ducting) has no
    # wind on its chart, and shipping zeros would put a fake calm in the
    # readout. Without them the tile is fill-only — the hover answers from
    # the product field and the barbs simply do not draw.
    us = vs = spd_kt = None
    if u is not None and v is not None:
        us = np.asarray(u, dtype="float64")[::sy, ::sx]
        vs = np.asarray(v, dtype="float64")[::sy, ::sx]
        spd_kt = np.hypot(us, vs) * 1.943844
    # A PRODUCT field rides beside the wind: the viewer paints it through
    # its own chart-sampled ramp (fmeta: label, lo/hi, ramp) instead of the
    # wind ramp, and the hover reads it in physical units. Quantized over
    # the chart's own ladder span, clipped like the chart's fill.
    fm = dict(fmeta or {})
    fq = None
    if field is not None and fm:
        fq = _quantize(np.asarray(field, dtype="float64")[::sy, ::sx],
                       fm.get("lo"), fm.get("hi"))
    # Boxology's band-index field (thickness only): a small SIGNED integer
    # per node, -8..8 cold..warm, 0 unshaded — shipped raw (offset +8 into a
    # byte), because it is categorical: the viewer samples it NEAREST and
    # never interpolates a band that is not there.
    bq = None
    if box is not None:
        _bb = (np.asarray(box)[::sy, ::sx].astype("int16") + 8)
        bq = base64.b64encode(np.clip(_bb, 0, 16)
                              .astype("uint8").tobytes()).decode("ascii")
    # ...and its readout's time, one byte per node beside the band byte
    # (fb_boxology.box_time_bytes: hours per box on a log scale, or the code
    # for why a shaded box carries none). Codes, not values -- the viewer
    # reads them NEAREST like the band, and the words for each held-back
    # code ride in box_meta["time"].
    btq = None
    if bq is not None and box_time is not None:
        btq = base64.b64encode(np.asarray(box_time, dtype="uint8")[::sy, ::sx]
                               .tobytes()).decode("ascii")
    # The precip-rate layer, same treatment: the chart draws it through a
    # BoundaryNorm, so a band INDEX per node (0 dry, 1..n the ladder, n+1
    # the over color) reproduces its exact banding — categorical, nearest.
    pq = None
    if pcp is not None:
        pq = base64.b64encode(np.clip(np.asarray(pcp)[::sy, ::sx], 0, 255)
                              .astype("uint8").tobytes()).decode("ascii")
    # ETOPO hillshade, the same one fb_topo lays under every drawn chart:
    # one SIGNED byte per node, 128 = no shading (flat ground and sea), and
    # the distance from 128 is the alpha. Raw and nearest like the other
    # categorical layers -- interpolating a shade across a coastline would
    # bleed terrain into the water the mask exists to keep clear.
    tq = None
    if topo is not None:
        tq = base64.b64encode(np.clip(np.asarray(topo)[::sy, ::sx], 0, 255)
                              .astype("uint8").tobytes()).decode("ascii")
    ext = [float(gx[0, 0]), float(gx[0, -1]),
           float(gy[0, 0]), float(gy[-1, 0])]
    return {
        "name": str(name),
        "source": str(source),
        "extent": ext,
        # Area decides paint order and hit-test priority in the viewer:
        # biggest first so a tight regional tile lands ON TOP of a broad one,
        # the same smallest-area-wins rule fb_pickmap uses for its boxes.
        "area": abs((ext[1] - ext[0]) * (ext[3] - ext[2])),
        "shape": [int(gx.shape[0]), int(gx.shape[1])],
        "speed": (_quantize(spd_kt, 0.0,
                            max(60.0, float(np.nanmax(spd_kt))))
                  if spd_kt is not None else None),
        "u": _quantize(us, -120.0, 120.0) if us is not None else None,
        "v": _quantize(vs, -120.0, 120.0) if vs is not None else None,
        # Point annotations (the 500wv chart's yellow-X vorticity maxima):
        # a marker and its value, drawn chart-style by the viewer.
        "marks": [{"lon": round(float(m["lon"]), 2),
                   "lat": round(float(m["lat"]), 2),
                   "v": round(float(m["v"]), 1)}
                  for m in (marks or [])],
        "fld": fq,
        "fmeta": ({"label": str(fm.get("label", "")),
                   "lo": float(fm.get("lo", 0.0)),
                   "hi": float(fm.get("hi", 1.0)),
                   "ramp": [[int(c) for c in row]
                            for row in fm.get("ramp", [])],
                   # the chart's own contourf ladder, for the colorbar's
                   # bands and tick labels
                   # what the chart's own contourf uses, so the terrain
                   # under the fill shows through by exactly as much here
                   # as it does on the drawn map
                   "alpha": float(fm.get("alpha", 0.9)),
                   "ticks": [round(float(t), 4)
                             for t in fm.get("ticks", [])]}
                  if fq is not None else None),
        # The thickness chart's own line FAMILIES: dashed, colored, the
        # three bold reference accents — style rides with each line so the
        # viewer draws the chart's hierarchy, not a generic contour set.
        "tlines": [{"dam": float(t2["dam"]), "color": str(t2["color"]),
                    "lw": round(float(t2["lw"]), 2),
                    "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                            for p in t2["pts"]]}
                   for t2 in (tlines or []) if len(t2.get("pts", [])) >= 2],
        # AIR-MASS ORIGIN's two channels. TRAILS are back-trajectories:
        # SOLID (tlines is dashed, being contours), each carrying its own
        # colour and the bolus count it delivered -- a signed decimal, where
        # tlines' label is a rounded contour value. AMLABELS are TEXT at a
        # point, which `marks` cannot carry: marks quantizes to a number and
        # an air-mass code is 'mTw'.
        "trails": [{"c": str(t3["color"]),
                    "b": round(float(t3["boluses"]), 2),
                    "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                            for p in t3["pts"]]}
                   for t3 in (trails or []) if len(t3.get("pts", [])) >= 2],
        "amlabels": [{"lon": round(float(a2["lon"]), 2),
                      "lat": round(float(a2["lat"]), 2),
                      "txt": str(a2["txt"])[:6],
                      "mod": bool(a2.get("mod", False)),
                      "tie": [[round(float(q[0]), 2), round(float(q[1]), 2)]
                              for q in (a2.get("tie") or [])]}
                     for a2 in (amlabels or []) if str(a2.get("txt", ""))],
        "box": bq,
        "box_meta": (dict(box_meta) if (bq is not None and box_meta) else None),
        "boxt": btq,
        "pcp": pq,
        "pcp_meta": (dict(pcp_meta) if (pq is not None and pcp_meta) else None),
        "topo": tq,
        "topo_meta": (dict(topo_meta)
                      if (tq is not None and topo_meta) else None),
        # An axis run carries `arrow` on the seed's LAST run — the viewer
        # draws the downstream arrowhead there, on that run's class, the
        # chart's own rule for where the arrow's color comes from.
        "axes": [{"pts": [[round(float(pt[0]), 3), round(float(pt[1]), 3)]
                          for pt in a.get("pts", [])],
                  "cls": a.get("cls", ""),
                  **({"arrow": True} if a.get("arrow") else {})}
                 for a in (axes or [])],
        # Streak isotach lines: per-class ladders in the chart's grayscale
        # (`g` is the gray level), labeled "<cls> <kt> kt" on zoom.
        "streaks": [{"kt": int(round(float(s["kt"]))),
                     "cls": s.get("cls", ""),
                     "g": round(float(s.get("g", 0.3)), 3),
                     "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                             for p in s.get("pts", [])]}
                    for s in (streaks or []) if len(s.get("pts", [])) >= 2],
        # Jet max ovals: the chart's green hatched ring, one per star
        # (weather_maps.jet_max_oval). `kt` is the bounding isotach, `seed`
        # zoom-gates a demoted star's oval with its star, and `closed` is
        # False for a ring that runs off the grid edge — stroked, never
        # hatched, since an open arc has no inside to fill.
        "jmax": [{"kt": int(round(float(o["kt"]))),
                  "peak": round(float(o.get("peak", o["kt"])), 1),
                  "seed": bool(o.get("seed", True)),
                  "closed": bool(o.get("closed", True)),
                  "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                          for p in o.get("pts", [])]}
                 for o in (jmax or []) if len(o.get("pts", [])) >= 4],
        "cores": [{"lon": round(float(c["lon"]), 3),
                   "lat": round(float(c["lat"]), 3),
                   "kt": round(float(c["kt"]), 1),
                   "cls": c.get("cls", ""),
                   "sup": bool(c.get("superposed", False)),
                   # seed=False is a demoted secondary max: starred on the
                   # chart, zoom-gated in the viewer so a world frame's ~95
                   # maxima do not open as ~95 stars
                   "seed": bool(c.get("seed", True))}
                  for c in (cores or [])],
        # Height contours as GEOMETRY: [{dam, pts}, ...] in the same dam the
        # charts label (see weather_maps.upper_air_height_levels). Two
        # decimals ~ a kilometer on the ground, well under the wire grid's
        # half degree, and the difference is a third of the payload.
        "hgt": [{"dam": int(round(float(ln["dam"]))),
                 "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                         for p in ln.get("pts", [])]}
                for ln in (hgt_lines or []) if len(ln.get("pts", [])) >= 2],
        # What the contour labels SAY: dam for the height ladders, mb for
        # the surface chart's isobars riding the same channel.
        "hgt_unit": str(hgt_unit),
        # Isolines of the tile's OWN field, on its own ladder — the surface
        # chart's 5 °F isotherms, the SST page's 2 °C ones. A SEPARATE
        # channel from `hgt` because it is a different line family wearing
        # a different treatment: `hgt` is the pressure/height line and
        # always draws draw_isobars' heavy black-on-white, while an
        # isotherm over a temperature fill is thin: dark and dashed by
        # default (the SST page), or — where the builder ships a `c` with
        # the line — drawn solid in the colour that value has on the
        # fill's own colorbar and cased in white, which is what
        # draw_labeled_isotherms does on the surface chart.
        #
        # `iso_step` is the ladder's interval, and it is on the wire rather
        # than inferred in the browser because it is what the viewer thins
        # by when a world frame packs the rungs solid: it has to know that
        # the rung between 30 °F and 40 °F is 35, not some multiple it
        # guessed from the values that happened to trace today.
        "iso": [{"v": round(float(ln["v"]), 2),
                 "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                         for p in ln["pts"]],
                 **({"c": str(ln["c"])} if ln.get("c") else {}),
                 **({"key": True} if ln.get("key") else {})}
                for ln in (iso or []) if len(ln.get("pts", [])) >= 2],
        "iso_unit": str(iso_unit),
        "iso_step": (float(iso_step) if iso_step else None),
        # Shortwave trough/ridge axes off the 500/700 height curvature —
        # the chart's own tracer harvested as lon/lat runs. The RIDGE
        # geometry ships smooth: the viewer zigzags it in pixels, so the
        # dress stays uniform at every zoom instead of shrinking with
        # the map the way a baked zigzag would.
        "swax": [{"kind": str(a["kind"]),
                  "pts": [[round(float(p[0]), 2), round(float(p[1]), 2)]
                          for p in a.get("pts", [])]}
                 for a in (swax or []) if len(a.get("pts", [])) >= 2],
        # Surface-analysis extras: field-derived H/L pressure centers, and
        # the measured obs (buoys, METARs) as station points the viewer
        # draws zoom-gated. Both arrive pre-rounded from fb_meso_global.
        "centers": list(centers or []),
        "obs": list(obs or []),
        # The morning's 24-hour gauge amounts (CoCoRaHS + ASOS), for the
        # globe's Precip switch: [lon, lat, inches, flags, id] rows, flags
        # 1 trace / 2 doubted / 4 airport, and the ladder they are colored
        # on in the meta, so the page holds no copy of it.
        "gauges": list(gauges or []),
        "gauges_meta": gauges_meta,
    }


def axes_image(fig, ax, px_per_deg=None, max_px=1400):
    """The MAP AXES of a real rendered chart, as (png_b64, extent).

    This is what makes a tile YOUR map rather than a heatmap of the same
    field: the pixels come from the chart the engine actually drew -- your
    isotach fill, jet streaks and axes, barbs, contours, city labels -- with
    the figure furniture (header, colorbar, margins) cropped away, because
    only the axes rectangle corresponds to a lon/lat box and can be placed on
    a shared map.

    The crop is exact for the reason fb_field_web spells out: on a FIXED
    canvas `ax.get_position()` maps to pixels as (x0*W, (1-y1)*H) and measures
    true to about a pixel. Matplotlib's y is bottom-up and the image's is
    top-down, which is the flip in the row arithmetic below.

    Every map axes in this suite is PlateCarree (checked: no adapter overrides
    it), so the cropped rectangle maps linearly onto its lon/lat extent and can
    be blitted as a rectangle. A projected axes could NOT be -- it would land
    the way the stretched view did, plausibly and wrongly -- so this refuses
    anything else rather than guessing.
    """
    import base64
    import io
    import cartopy.crs as ccrs
    from PIL import Image

    proj = getattr(ax, "projection", None)
    if not isinstance(proj, ccrs.PlateCarree):
        raise ValueError(f"{type(proj).__name__} is not PlateCarree; its "
                         f"pixels do not map linearly to a lon/lat box")
    # A CAPTURED figure arrives with no renderer attached -- fb_figcapture
    # hands back the Figure itself, and a Figure that was never shown or saved
    # carries the base FigureCanvasBase, which has no buffer_rgba. Attaching an
    # Agg canvas is what gives it one; it rasterizes the SAME artists, so this
    # reads the chart that was drawn rather than re-drawing a different one.
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    if not hasattr(fig.canvas, "buffer_rgba"):
        FigureCanvasAgg(fig)
    fig.canvas.draw()
    buf = np.asarray(fig.canvas.buffer_rgba())
    h, w = buf.shape[0], buf.shape[1]
    p = ax.get_position()
    x0, x1 = int(round(p.x0 * w)), int(round(p.x1 * w))
    y0, y1 = int(round((1 - p.y1) * h)), int(round((1 - p.y0) * h))
    x0, x1 = max(0, x0), min(w, x1)
    y0, y1 = max(0, y0), min(h, y1)
    if x1 - x0 < 2 or y1 - y0 < 2:
        raise ValueError("the map axes cropped to nothing")
    img = Image.fromarray(buf[y0:y1, x0:x1], "RGBA")
    west, east, south, north = ax.get_extent(ccrs.PlateCarree())

    # Size by GEOGRAPHY, not by the figure it came out of. A tile's job on a
    # stitched map is to carry a certain amount of detail per degree, and the
    # figures do not agree about that -- a 20-degree polar box and a 118-degree
    # overview both render onto a similar canvas, so sizing by pixels would
    # give the small box six times the detail density of the big one and spend
    # the file budget on it. At the default the whole world is about 2900 px
    # across, which is a real desktop view with room to zoom.
    span = max(1e-6, abs(east - west))
    ppd = TILE_PX_PER_DEG if px_per_deg is None else px_per_deg
    want = int(min(max_px, max(64, round(span * ppd))))
    if want != img.width:
        img = img.resize((want, max(1, round(img.height * want / img.width))),
                         Image.LANCZOS)

    # A 256-colour palette, which is very nearly lossless HERE and nowhere
    # near it in general: a filled contour chart is built from a discrete
    # colour ladder plus black line work, so it has few true colours to begin
    # with. Measured on the CONUS 300 mb chart, this is a quarter the size of
    # full-colour PNG with the barbs and labels still crisp -- which JPEG at a
    # comparable size does not manage, because it rings every thin dark line.
    out = io.BytesIO()
    img.convert("RGB").convert(
        "P", palette=Image.ADAPTIVE, colors=256).save(
            out, format="PNG", optimize=True)
    return (base64.b64encode(out.getvalue()).decode("ascii"),
            [float(west), float(east), float(south), float(north)])


def map_tile(fig, ax, name="", source="", grid_x=None, grid_y=None,
             u=None, v=None, axes=None, cores=None):
    """A tile that SHOWS the real chart and still ANSWERS from the array.

    The picture is the engine's own render; the optional field rides along so
    hovering reports the wind at that point rather than sampling a pixel. They
    describe the same place because they come from the same run.
    """
    img_b64, ext = axes_image(fig, ax)
    t = {"name": str(name), "source": str(source),
         "extent": ext,
         "area": abs((ext[1] - ext[0]) * (ext[3] - ext[2])),
         "img": img_b64,
         "shape": None, "speed": None, "u": None, "v": None,
         "fld": None, "fmeta": None, "marks": [],
         "trails": [], "amlabels": [],
         "hgt_unit": "dam", "centers": [], "obs": [],
         "gauges": [], "gauges_meta": None,
         "iso": [], "iso_unit": "", "iso_step": None, "swax": [],
         "axes": [], "cores": [], "hgt": [], "streaks": [], "jmax": [],
         "tlines": [], "box": None, "box_meta": None, "boxt": None,
         "pcp": None, "pcp_meta": None, "topo": None, "topo_meta": None}
    if grid_x is not None and u is not None and v is not None:
        field = tile(grid_x, grid_y, u, v, name, source, axes, cores)
        # The IMAGE's extent wins: it is what the viewer draws, and the field
        # is only ever asked "what is the value here".
        for k in ("shape", "speed", "u", "v", "axes", "cores", "hgt",
                  "streaks", "jmax", "fld", "fmeta", "marks", "hgt_unit",
                  "centers", "obs", "iso", "iso_unit", "iso_step", "swax",
                  "gauges", "gauges_meta"):
            t[k] = field[k]
        t["field_extent"] = field["extent"]
    return t


def payload(tiles, meta=None, overlays=None):
    """The wire payload: a stitched set of tiles, biggest first.

    Sorted HERE rather than in the viewer so the paint order is a property of
    the data — a tile added later cannot land under one it should cover.
    The theme rides every payload: the viewer built without one falls back
    to its baked-in look, but a FrostByte emit always looks like FrostByte.

    `overlays` BAKES a live-overlay bundle (fb_globe_overlays.bundle) into
    the page. Normally there is none: the overlays are pushed into the
    loaded viewer on their own clock, precisely so a 45-minute globe build
    does not decide how old the satellite is. A baked one is for the page
    that leaves this process — a globe saved with what it was showing, or a
    shipped sample — where "the imagery that was on it" has to travel with
    the file or be lost.
    """
    out = {
        "meta": dict(meta or {}),
        "theme": theme(),
        "tiles": sorted(tiles, key=lambda t: -t["area"]),
    }
    if overlays:
        out["overlays"] = overlays
    return fb_web_assets.clean(out)


def _assets():
    return {"__FB_COAST_JS__": fb_web_assets.coastline_js(),
            "__FB_BORDERS_JS__": fb_web_assets.borders_js(),
            "__FB_LAKES_JS__": fb_web_assets.lakes_js(),
            "__FB_RIVERS_JS__": fb_web_assets.rivers_js(),
            "__FB_COUNTIES_JS__": fb_web_assets.counties_js(),
            "__FB_ROADS_JS__": fb_web_assets.roads_js(),
            "__FB_CITIES_JS__": fb_web_assets.cities_js()}


def write_viewer(data, out_path, template=None):
    return fb_web_assets.bake(
        template or TEMPLATE, out_path, data, PLACEHOLDER, assets=_assets())


def refresh_pages(root, template=None):
    """Re-skin every globe page under `root` that was baked by a different
    viewer than this build ships. Returns (rewritten, looked_at).

    The GUI runs this once per launch as a background lane, which is what
    makes an upgrade reach the pages already in the cache -- see
    fb_web_assets.reskin. Every globe in the app is this one viewer
    (mesoanalysis, storm, Satellite & Radar, Space & Astro's field globe), so
    one sweep covers them all; a page of another family has no fb-data tag
    and is passed over. One bad page never stops the sweep."""
    import hashlib
    import logging
    # ONE SWEEP PER VIEWER, not per launch: the stamp is the viewer's own
    # source, and every page baked after the sweep is current by construction.
    # Without it each launch would read the whole cache (2 GB and more) to
    # learn that nothing had changed.
    sig = hashlib.blake2b(digest_size=16)
    with open(template or TEMPLATE, "rb") as fh:
        sig.update(fh.read())
    sig.update(fb_web_assets.core_js().encode("utf-8"))
    sig.update(fb_web_assets.core_css().encode("utf-8"))
    sig = sig.hexdigest()
    stamp = os.path.join(root, SWEPT_STAMP)
    try:
        with open(stamp, "r", encoding="utf-8") as fh:
            if fh.read().strip() == sig:
                return 0, 0
    except OSError:
        pass

    shell = None
    done = seen = 0
    for folder, _dirs, files in os.walk(root):
        for name in sorted(files):
            if not name.endswith(".html"):
                continue
            path = os.path.join(folder, name)
            try:
                if shell is None:
                    shell = fb_web_assets._shell(template or TEMPLATE,
                                                 PLACEHOLDER, _assets())
                seen += 1
                if fb_web_assets.reskin(path, shell):
                    done += 1
            except Exception:                                  # noqa: BLE001
                logging.getLogger(__name__).warning(
                    "refresh_pages: left %s as it was", path, exc_info=True)
    try:
        with open(stamp, "w", encoding="utf-8") as fh:
            fh.write(sig + "\n")
    except OSError:
        pass
    return done, seen


def emit(out_dir, basename, tiles, meta=None, overlays=None):
    """Stitch `tiles` and write `<out_dir>/<basename>.html`. Returns the path.

    Whatever tiles you have is a valid map: regions that have not been built
    are simply absent, and the viewer leaves that ground bare rather than
    inventing a field over it. Adding a region later is one more tile, not a
    re-render of the others.
    """
    if isinstance(tiles, dict):
        tiles = [tiles]
    if not tiles:
        raise ValueError("a stitched viewer needs at least one tile")
    out = os.path.join(out_dir, basename + ".html")
    return write_viewer(payload(tiles, meta, overlays), out)


if __name__ == "__main__":
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--refresh":
        _done, _seen = refresh_pages(sys.argv[2])
        print("re-skinned %d of %d pages under %s" % (_done, _seen, sys.argv[2]))
    else:
        sys.exit("usage: fb_meso_web.py --refresh <cache root>")
