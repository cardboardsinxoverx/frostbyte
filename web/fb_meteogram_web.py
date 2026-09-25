#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte interactive meteogram — the bridge between a point-forecast run and
the browser-side viewer (gui_web/meteogram_viewer.html).

Why this exists
---------------
A meteogram PNG answers "what is the forecast". It cannot answer "what exactly
is the temperature at 18Z Thursday", and on a 31-member GEFS plume it cannot
answer "which member is the cold one" at all — the spaghetti is deliberately
drawn at alpha 0.16, so the outlier you want to interrogate is the one you can
least see. Both are questions a forecaster asks of a plume constantly.

So a point-forecast run ALSO drops a self-contained HTML file next to the PNG:
the same series, redrawn in the browser, where you can hover for the exact
value at the nearest real step, click a member to isolate it, and drop whole
traces out of the picture.

One payload serves both the deterministic meteogram (a handful of named lines)
and the ensemble plume (a member block plus percentile envelopes) — a panel
simply carries whichever parts it has.

Contract
--------
    import fb_meteogram_web
    html = fb_meteogram_web.emit(out_dir, basename, meta=..., times=[...],
                                 panels=[...], png_name=...)

`times` is a sequence of aware datetimes (or epoch milliseconds). Panels are
built with `panel()` / `series()` / `band()` / `members()` so a product never
has to know the wire format. Values arrive as plain float sequences already in
display units — this module converts nothing, so the HTML can never disagree
with the figure about what the forecast says.

The written file has the payload and the shared core (gui_web/fb_core.{css,js})
baked in, so it works from disk with no server and no network.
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

import datetime
import logging
import os

import fb_web_assets

logger = logging.getLogger(__name__)

try:
    import fb_paths
    _BASE_DIR = fb_paths.BASE_DIR
except Exception:                                   # standalone / test import
    _BASE_DIR = _fb_sources.ROOT

TEMPLATE = os.path.join(_BASE_DIR, "gui_web", "meteogram_viewer.html")
PLACEHOLDER = "__FB_METEOGRAM_DATA__"


# ---------------------------------------------------------------------------
# Time
# ---------------------------------------------------------------------------
def to_epoch_ms(times):
    """A sequence of datetimes (or numbers) as integer epoch milliseconds.

    Naive datetimes are read as UTC. Every product feeding this builds its time
    axis from a model cycle, which is UTC by construction — guessing local time
    for a naive stamp would silently shift a plume by the box's offset."""
    out = []
    for t in times or []:
        if isinstance(t, datetime.datetime):
            if t.tzinfo is None:
                t = t.replace(tzinfo=datetime.timezone.utc)
            out.append(int(t.timestamp() * 1000))
        elif hasattr(t, "item") and not isinstance(t, (int, float)):
            # numpy.datetime64 — nanoseconds since epoch once viewed as int64.
            try:
                out.append(int(t.astype("datetime64[ms]").astype("int64")))
            except Exception:
                out.append(None)
        else:
            v = fb_web_assets.num(t, 0)
            out.append(None if v is None else int(v))
    return out


# ---------------------------------------------------------------------------
# Panel parts
# ---------------------------------------------------------------------------
def series(key, label, values, color="#00BFFF", width=2.0, dash=None,
           nd=2, emphasis=False, mode="line", point_colors=None):
    """One named trace on a panel.

    `dash` is a JS canvas dash array ([5, 2] for the control member's dashed
    white). `emphasis` marks the line the panel is really about — the viewer
    keeps it on top and reports it first in the hover readout.

    `mode` picks the mark, and it is not cosmetic:

      "line" — a continuous quantity, joined between samples.
      "dots" — samples that must NOT be joined. Two kinds need this. A CIRCULAR
               quantity (wind direction) wraps 350 -> 10 and a line draws a
               full-height stripe across the panel at every wrap. A SPARSE one
               (cloud bases, which only exist when a layer was reported) draws
               a ramp between observations hours apart that nobody made. Both
               are scatter on the figure for the same reason.
      "bars"  — an amount accumulated in a bucket, not a value sampled at an
                instant: hourly precipitation is the hour's total, and joining
                bucket to bucket implies a rate between them.

    `point_colors` gives a per-sample color (precip bars colored by type), and
    falls back to `color` wherever it is None."""
    return {"key": key, "label": label, "color": color, "width": float(width),
            "dash": list(dash) if dash else None, "emphasis": bool(emphasis),
            "mode": mode,
            "point_colors": list(point_colors) if point_colors else None,
            "values": fb_web_assets.col(values, nd)}


def band(key, label, lo, hi, color="#00BFFF", alpha=0.16, nd=2):
    """A shaded envelope between two series — a percentile spread, or the
    climatological normal range behind the temperature panel."""
    return {"key": key, "label": label, "color": color, "alpha": float(alpha),
            "lo": fb_web_assets.col(lo, nd), "hi": fb_web_assets.col(hi, nd)}


def members(labels, values, color="#00BFFF", nd=2):
    """The ensemble spaghetti block: one row per member, one column per step.

    Kept separate from `series` because the viewer draws it as a single
    translucent mass and hit-tests it as a group — with 31 members, a legend
    chip each would be a wall of chips nobody clicks."""
    rows = [fb_web_assets.col(row, nd) for row in (values if values is not None else [])]
    return {"labels": [str(x) for x in (labels or [])], "color": color,
            "values": rows}


def panel(key, label, unit=None, color="#00BFFF", digits=1, floor=None,
          series_=None, members_=None, bands=None, note=None, ceil=None,
          yticks=None):
    """One stacked panel of the meteogram.

    `floor` / `ceil` pin the y-axis (0 for precip and CAPE, matching the
    figure's `set_ylim(bottom=0)`); leave None to fit the data.

    `yticks` is [(value, label), ...] for an axis whose numbers are not the
    point — wind direction reads N/E/S/W, not 0/90/180/270, and pinning the
    ticks pins the range with them so the compass does not rescale to whatever
    the station happened to report."""
    return {"key": key, "label": label, "unit": unit, "color": color,
            "digits": int(digits), "floor": fb_web_assets.num(floor, 4),
            "ceil": fb_web_assets.num(ceil, 4), "note": note,
            "yticks": ([[fb_web_assets.num(v, 4), str(t)] for v, t in yticks]
                       if yticks else None),
            "series": list(series_ or []),
            "members": members_,
            "bands": list(bands or [])}


# ---------------------------------------------------------------------------
def build_payload(meta, times, panels, png_name=None):
    """Assemble the JSON payload the viewer reads.

    meta   : dict — title, subtitle, location, lat, lon, cycle, stamp, generated
    times  : shared x axis (datetimes or epoch ms), one entry per step
    panels : [panel(...)] top to bottom, exactly as the figure stacks them
    """
    t = to_epoch_ms(times)

    # A step with no time cannot be placed on the axis, and every series is
    # indexed positionally against it — so drop the column everywhere at once
    # rather than making the viewer guard each loop (the same contract the
    # Skew-T payload keeps for levels with no pressure).
    keep = [i for i, v in enumerate(t) if v is not None]
    t = [t[i] for i in keep]

    def _pick(seq):
        return [seq[i] if i < len(seq) else None for i in keep]

    out_panels = []
    for p in panels or []:
        p = dict(p)
        p["series"] = [dict(s, values=_pick(s.get("values") or []))
                       for s in p.get("series") or []]
        p["bands"] = [dict(b, lo=_pick(b.get("lo") or []),
                           hi=_pick(b.get("hi") or []))
                      for b in p.get("bands") or []]

        # A trace with nothing in it draws nothing but still claims a legend
        # chip, and a chip that does nothing when clicked reads as a broken
        # page. Georgia in August has no wind chill and a clear day has no
        # cloud bases — the element is simply absent, not zero, so it should
        # not appear at all.
        p["series"] = [s for s in p["series"]
                       if any(v is not None for v in s["values"])]
        p["bands"] = [b for b in p["bands"]
                      if any(v is not None for v in b["lo"])
                      and any(v is not None for v in b["hi"])]
        if p.get("members"):
            m = dict(p["members"])
            m["values"] = [_pick(r) for r in m.get("values") or []]
            # A member that never posted is an all-NaN row; it draws nothing
            # and only pads the payload, so it does not travel. Labels are
            # positional against the rows, so they get filtered in step —
            # otherwise isolating member 12 in the viewer names member 9.
            labels = list(m.get("labels") or [])
            live = [i for i, r in enumerate(m["values"])
                    if any(v is not None for v in r)]
            if len(live) < len(m["values"]):
                m["values"] = [m["values"][i] for i in live]
                m["labels"] = [labels[i] if i < len(labels) else f"m{i:02d}"
                               for i in live]
            p["members"] = m if m["values"] else None
        # A panel left with nothing to draw is an empty frame with a label on
        # it, which reads as a failed fetch rather than an absent element.
        if p["series"] or p["bands"] or p["members"]:
            out_panels.append(p)

    return fb_web_assets.clean({
        "meta": dict(meta or {}),
        "times": t,
        "panels": out_panels,
        "png": png_name,
    })


def write_viewer(payload, out_path, template=None):
    """Bake `payload` and the shared core into the template, write to
    `out_path`."""
    return fb_web_assets.bake(template or TEMPLATE, out_path, payload, PLACEHOLDER)


def emit(out_dir, basename, **kwargs):
    """Build the payload and write `<out_dir>/<basename>.html`. Returns the
    path, and prints the marker the GUI's job runner scrapes so the run's
    Interactive button knows the export happened."""
    payload = build_payload(**kwargs)
    out_path = os.path.join(out_dir, f"{basename}.html")
    write_viewer(payload, out_path)
    logger.info("Interactive meteogram written to: %s", out_path)
    print(f"🌐 Interactive: {out_path}", flush=True)
    return out_path
