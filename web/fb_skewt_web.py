#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte interactive Skew-T — the bridge between skewt.py's matplotlib run and
the browser-side viewer (gui_web/skewt_viewer.html).

Why this exists
---------------
The static Skew-T is a 30x15" matplotlib figure: gorgeous, print-ready, and
completely inert. Everything a forecaster wants to DO with a sounding — lift a
parcel from a level that isn't the surface, measure the shear across a layer he
picked himself, read the exact numbers off a trace instead of eyeballing them —
needs a live diagram. So the plotting run ALSO drops a self-contained HTML file
next to the PNG: the same profile, redrawn in the browser, where it can be
poked at.

Nothing here touches the figure. `emit()` is called after `savefig` and is
wrapped in a try/except at the call site, so a failure costs the interactive
copy and nothing else.

Contract
--------
    import fb_skewt_web
    html = fb_skewt_web.emit(out_dir, basename, meta=..., p=..., z=..., t=...,
                             td=..., u_kt=..., v_kt=..., parcels=..., ...)

Arrays arrive as plain float sequences in forecaster units (hPa, m MSL, degC,
knots) — no pint, no masked arrays. `emit` sanitizes NaNs into JSON nulls and
writes `<basename>.html`, returning its path.

The viewer template carries a `__FB_SOUNDING_DATA__` placeholder; the written
copy has the payload baked in, so the file works from disk with no server, no
network, and no sidecar JSON. The GUI loads that same file in a
QWebEngineView — one artifact serves both the in-app pane and the browser.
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

import json
import logging
import os

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "skewt_viewer.html")
PLACEHOLDER = "__FB_SOUNDING_DATA__"


# ---------------------------------------------------------------------------
# Sanitizers — SHARPpy hands back MaskedConstants and -9999 flags, MetPy hands
# back pint Quantities, and JSON accepts neither. Everything funnels through
# here so a single bad level can't take the whole payload down.
#
# The implementations moved to fb_web_assets once the meteogram and track
# viewers needed the same guards; these names stay as the module's own vocabulary
# (and because test_skewt_web.py reaches for _clean directly).
# ---------------------------------------------------------------------------
_num = fb_web_assets.num
_col = fb_web_assets.col
_clean = fb_web_assets.clean


def _pair(vec, nd=2):
    """A (u, v) storm-motion vector, or None if either half is missing."""
    try:
        a, b = _num(vec[0], nd), _num(vec[1], nd)
    except Exception:
        return None
    return None if a is None or b is None else [a, b]


def _parcel(stats):
    """One SHARPpy parcel's stats dict, sanitized. Heights are meters MSL (that
    is what skewt.py's extract_pcl resolves them to), CAPE/CIN J/kg, LI degC."""
    if not isinstance(stats, dict):
        return None
    out = {k: _num(stats.get(k), 1) for k in
           ("cape", "cin", "li", "lcl", "lfc", "el", "mpl")}
    return out


# ---------------------------------------------------------------------------
def build_payload(meta, p, z, t, td, u_kt, v_kt,
                  parcels=None, storm=None, eil=None, indices=None,
                  png_name=None):
    """Assemble the JSON payload the viewer reads.

    meta     : dict — station, title, subtitle, stamp, lat, lon, source, model
    p/z/t/td : sequences, bottom level first (hPa / m MSL / degC / degC)
    u_kt,v_kt: wind components in KNOTS (the viewer's native wind unit)
    parcels  : {"sb": stats, "ml": stats, "mu": stats} from extract_pcl
    storm    : {"rm": (u,v), "lm": (u,v), "mw": (u,v)} in knots
    eil      : {"pbot": hPa, "ptop": hPa} effective inflow layer, or None
    indices  : [{"group","label","value","color"}] — pre-formatted strings, so
               the browser panel reads exactly like the figure's index table
    """
    levels = {"p": _col(p, 2), "z": _col(z, 1), "t": _col(t, 2),
              "td": _col(td, 2), "u": _col(u_kt, 2), "v": _col(v_kt, 2)}

    # A level is only usable if it has a pressure AND a temperature; the viewer
    # would otherwise have to guard every loop it runs over the profile.
    keep = [i for i in range(len(levels["p"]))
            if levels["p"][i] is not None and levels["t"][i] is not None]
    levels = {k: [v[i] for i in keep] for k, v in levels.items()}

    storm = storm or {}
    payload = {
        "meta": dict(meta or {}),
        "levels": levels,
        "parcels": {k: _parcel(v) for k, v in (parcels or {}).items()},
        "storm": {k: _pair(storm.get(k)) for k in ("rm", "lm", "mw")},
        "eil": ({"pbot": _num((eil or {}).get("pbot")),
                 "ptop": _num((eil or {}).get("ptop"))} if eil else None),
        "indices": list(indices or []),
        "png": png_name,
    }
    if payload["eil"] and (payload["eil"]["pbot"] is None
                           or payload["eil"]["ptop"] is None):
        payload["eil"] = None
    # Everything this function builds went through _num, but `meta` is passed
    # straight through from the caller — and that is exactly where the first
    # NaN came from. Clean the whole thing so build_payload's contract is
    # "JSON-safe", not "JSON-safe except the parts you supplied".
    return _clean(payload)


def write_viewer(payload, out_path, template=None):
    """Bake `payload` into the viewer template and write it to `out_path`."""
    template = template or TEMPLATE
    with open(template, "r", encoding="utf-8") as fh:
        html = fh.read()
    if PLACEHOLDER not in html:
        raise ValueError(f"{template} has no {PLACEHOLDER} placeholder")

    # The payload rides inside a <script type="application/json"> block, so the
    # only sequence that could escape it is a literal "</script>". json.dumps
    # leaves the forward slash alone, hence the explicit break-up below.
    blob = json.dumps(_clean(payload), allow_nan=False).replace("</", "<\\/")
    html = html.replace(PLACEHOLDER, blob)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        fh.write(html)
    return out_path


def emit(out_dir, basename, **kwargs):
    """Build the payload and write `<out_dir>/<basename>.html`. Returns the
    path, and prints the marker the GUI's job runner scrapes so the run's
    Interactive button knows the export happened."""
    payload = build_payload(**kwargs)
    out_path = os.path.join(out_dir, f"{basename}.html")
    write_viewer(payload, out_path)
    logger.info("Interactive Skew-T written to: %s", out_path)
    print(f"🌐 Interactive: {out_path}", flush=True)
    return out_path
