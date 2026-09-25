#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte interactive field — a 2-D product (cross-section, and anything else
that fills a plane) with a live readout over the real figure.

Why this exists, and why it does NOT redraw the plot
----------------------------------------------------
The Skew-T, meteogram and track viewers redraw their product in canvas, because
their content is a handful of lines and redrawing buys real interaction — a
parcel lifted from an arbitrary level is a calculation, not a picture of one.

A cross-section is not that. It is filled RH, temperature contours, four kinds
of hazard hatching, wind barbs and a shear panel — thousands of polygons that
matplotlib already places correctly and that no reimplementation would match.
Porting it would be weeks of work to arrive back where the PNG started.

But the one thing the PNG cannot do is answer "what is the RH at FL240 over
that ridge", which is the question the chart exists to raise. So this bakes the
FIGURE ITSELF in as the backdrop and puts the DATA GRID behind it: hover maps a
pixel back through the axes transform to (x, p), snaps to the nearest real grid
cell, and reads every field out at once.

The picture is therefore guaranteed to agree with the numbers — they are the
same render and the same array.

Geometry
--------
The backdrop is rendered on a FIXED canvas (no bbox_inches='tight'), because
that is the only way the axes rectangle is knowable exactly: with a fixed
canvas, `ax.get_position()` maps to pixels as (x0*W, (1-y1)*H) and measures
true to about a pixel — the width of the axes' own antialiased edge. A tight
bbox crops by an amount matplotlib does not report, and every hover would be
off by that unknown margin.

Contract
--------
    import fb_field_web
    fb_field_web.emit(out_dir, basename, fig=fig, ax=ax,
                      x=dist_nm, y=levels_hpa,
                      fields=[fb_field_web.field("rh", "RH", RH, "%"), ...],
                      meta={...}, marks=[...])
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
import io
import logging
import os

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "field_viewer.html")
PLACEHOLDER = "__FB_FIELD_DATA__"

# A cross-section is interpolated to ~500 steps along the route, which is far
# more resolution than a cursor can ask for: at 1600 px wide, 500 columns is
# three pixels each. Thinning to ~220 keeps every hover landing on a distinct
# cell while cutting the payload well over half.
MAX_COLS = 220
BACKDROP_DPI = 110


def field(key, label, values, unit=None, digits=1, nd=2):
    """One 2-D field, shaped (ny, nx) to match the grid's (y, x)."""
    rows = [fb_web_assets.col(row, nd) for row in (values if values is not None else [])]
    return {"key": key, "label": label, "unit": unit, "digits": int(digits),
            "values": rows}


def _thin(x, fields, max_cols):
    """Drop columns evenly until the grid is at most `max_cols` wide.

    Evenly rather than by averaging: a hover has to report a value the model
    actually produced at a place it actually produced it, and a smoothed column
    is neither."""
    n = len(x)
    if n <= max_cols:
        return x, fields, 1
    step = int(-(-n // max_cols))          # ceil
    keep = list(range(0, n, step))
    x2 = [x[i] for i in keep]
    f2 = []
    for f in fields:
        f = dict(f)
        f["values"] = [[row[i] for i in keep] for row in f["values"]]
        f2.append(f)
    return x2, f2, step


def backdrop(fig, ax, dpi=BACKDROP_DPI, fmt="png"):
    """Render `fig` on a fixed canvas and report where `ax` landed in it.

    Returns (mime, base64, w, h, [x0, y0, x1, y1]). See the module docstring
    for why the canvas must not be cropped."""
    buf = io.BytesIO()
    fig.savefig(buf, dpi=dpi, format=fmt, facecolor=fig.get_facecolor())
    data = buf.getvalue()

    w_in, h_in = fig.get_size_inches()
    W, H = int(round(w_in * dpi)), int(round(h_in * dpi))
    pos = ax.get_position()
    rect = [pos.x0 * W, (1.0 - pos.y1) * H, pos.x1 * W, (1.0 - pos.y0) * H]
    return (f"image/{fmt}", base64.b64encode(data).decode("ascii"), W, H,
            [round(v, 2) for v in rect])


def _clip_levels(y, fields, ylim):
    """Drop rows the figure does not plot.

    A GFS isobaric coordinate runs to 0.01 hPa, while the section is drawn
    1030->100. Carrying the stratosphere costs payload for rows nobody can
    point at, and worse, leaves the viewer able to snap a readout onto a level
    that is not on the chart — a number with no ink behind it."""
    if not ylim or len(ylim) != 2:
        return y, fields
    lo, hi = min(ylim), max(ylim)
    keep = [i for i, v in enumerate(y) if v is not None and lo <= v <= hi]
    if len(keep) == len(y) or not keep:
        return y, fields
    y2 = [y[i] for i in keep]
    f2 = []
    for f in fields:
        f = dict(f)
        f["values"] = [f["values"][i] for i in keep if i < len(f["values"])]
        f2.append(f)
    return y2, f2


def build_payload(image, axes, x, y, fields, meta=None, marks=None,
                  png_name=None):
    """Assemble the payload the viewer reads.

    axes : {"xlim": [a, b], "ylim": [a, b], "ylog": bool} in DATA coordinates.
           ylim may be inverted (pressure grows downward), which the viewer
           handles by reading the limits as given rather than sorting them.
    """
    x = fb_web_assets.col(x, 3)
    y = fb_web_assets.col(y, 3)
    fields = list(fields or [])
    y, fields = _clip_levels(y, fields, (axes or {}).get("ylim"))
    x, fields, step = _thin(x, fields, MAX_COLS)
    return fb_web_assets.clean({
        "meta": dict(meta or {}),
        "image": image,
        "axes": dict(axes or {}),
        "grid": {"x": x, "y": y, "thinned": step},
        "fields": fields,
        "marks": list(marks or []),
        "png": png_name,
    })


def write_viewer(payload, out_path, template=None):
    return fb_web_assets.bake(template or TEMPLATE, out_path, payload, PLACEHOLDER)


def emit(out_dir, basename, fig, ax, x, y, fields, meta=None, marks=None,
         axes=None, png_name=None, dpi=BACKDROP_DPI):
    """Render the backdrop, build the payload, write `<out_dir>/<basename>.html`."""
    mime, b64, W, H, rect = backdrop(fig, ax, dpi=dpi)

    ax_info = dict(axes or {})
    ax_info.setdefault("xlim", [float(v) for v in ax.get_xlim()])
    ax_info.setdefault("ylim", [float(v) for v in ax.get_ylim()])
    ax_info.setdefault("ylog", ax.get_yscale() == "log")
    ax_info["px"] = rect

    payload = build_payload(
        image={"mime": mime, "data": b64, "w": W, "h": H},
        axes=ax_info, x=x, y=y, fields=fields, meta=meta, marks=marks,
        png_name=png_name)

    out_path = os.path.join(out_dir, f"{basename}.html")
    write_viewer(payload, out_path)
    logger.info("Interactive field written to: %s", out_path)
    print(f"🌐 Interactive: {out_path}", flush=True)
    return out_path
