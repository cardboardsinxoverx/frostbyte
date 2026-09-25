#!/usr/bin/env python
"""FrostByte 14-Day Severe Weather Outlook — thunder / damaging wind / hail /
tornado / any-severe probabilities, days 1-14, on the outlook-family theme.

Data: gefs_severe.py (31-member GEFS environment probabilities, S3 byte-range
fetch, cached per cycle). Official guidance rides ON TOP as outlines: the SPC
day 1-2 hazard probabilities / day 3 any-severe (weather_maps' existing
geojson fetchers), the day 4-8 probabilistic outlook (new MapServer fetch,
layers 21-25 of the same SPC_wx_outlks service the ERO/CPC charts use), and
the categorical TSTM / MRGL lines where no hazard-specific product exists.
The two quantities are deliberately distinct on the chart: FILLS are "% of
GEFS members whose environment supports the hazard within 100 km that day"
(large numbers), OUTLINES are SPC's within-25-mi event probabilities (small
numbers) — the legend says so.

--calibrated collapses that distinction, which is the point of it: the fill
becomes the fitted probability of a storm report within 25 mi (see
severe_calibrate.py), plotted on SPC's own 2-45% thresholds, so the fill and
the outlines can finally be read against each other. It refuses to run rather
than degrade — no calibration file, a calibration fitted on a different
gefs_severe.recipe(), or a lead with no fitted curve all produce an error or a
blanked panel, never a raw member fraction wearing a calibrated label.

Products (one PNG each):
    calendar (default)  3x5 grid: 14 day-panels + legend cell
    --animate           14 full-size day frames + ANIM_* manifest (GUI player)

CLI:  severe_outlook.py {thunder|wind|hail|torn|any|all} [--animate]
          [--fps N] [--members N] [--cycle YYYYMMDDHH] [--days N]
          [--no-spc] [--workers N] [--sector KEY] [--calibrated]
--sector crops to a weather_maps SPC mesoscale sector (nw..se); the GEFS
fetch and probability grids stay CONUS-wide, only the view/titles change.
'all' renders every hazard's calendar, any-severe LAST (the GUI previews the
last-saved PNG of a job).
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

import argparse
import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.patches as mpatches
import matplotlib.patheffects as pe
from matplotlib.patches import PathPatch
import cartopy.crs as ccrs

import weather_maps as wm
import gefs_severe as gs

log = logging.getLogger(__name__)

# --- hazard styling: title, prob contour levels (% of members), band colors -
HAZARD_STYLE = {
    "thunder": {
        "title": "Thunderstorm Potential",
        "levels": [10, 30, 50, 70, 90],
        "colors": ["#2E7D32", "#5DA84C", "#9CCC3E", "#EEDC3A", "#FFA726"],
    },
    "any": {
        "title": "Any Severe Weather Potential",
        "levels": [5, 15, 30, 45, 60, 75],
        "colors": ["#46648C", "#2E9E7B", "#D9C93B", "#E8963C", "#D9442B",
                   "#B03BC4"],
    },
    "wind": {
        "title": "Damaging Wind Potential",
        "levels": [5, 15, 30, 45, 60, 75],
        "colors": ["#3B6FA0", "#2FA3C7", "#39C0A8", "#E0C93F", "#E8793C",
                   "#C22F6E"],
    },
    "hail": {
        "title": "Large Hail Potential",
        "levels": [5, 15, 30, 45, 60, 75],
        "colors": ["#3F7D4E", "#4CAF50", "#9CCC65", "#FFE23A", "#FF9838",
                   "#E5484D"],
    },
    "torn": {
        "title": "Tornado Potential",
        "levels": [5, 15, 30, 45, 60, 75],
        "colors": ["#44496E", "#7E6BC4", "#C2519E", "#E0442B", "#FF7B2E",
                   "#FFC53A"],
    },
}
HAZARD_ORDER = ("thunder", "torn", "hail", "wind", "any")   # 'all' render order

# Calibrated mode plots a completely different quantity — the probability of a
# report within 25 mi, not a member fraction — and it lives in a much smaller
# range. Reusing the raw 5-75% bands would render every calibrated day blank.
# These are SPC's own outlook thresholds, which is the point: once calibrated,
# the fill and the SPC outlines finally mean the same thing and can be read
# against each other.
CALIB_LEVELS = [2, 5, 10, 15, 30, 45]

_D48_COLORS = {15: "#E6C34A", 30: "#E8963C"}   # SPC day 4-8 prob outline hues


# ----------------------------------------------------------- SPC overlays ---

def _fetch_spc_day48(day):
    """SPC Day 4-8 probabilistic outlook (15/30% any-severe) off the NOAA IDP
    vector MapServer (layer 21 = day 4 .. 25 = day 8). A no-areas day is one
    placeholder feature with dn=0 — skipped. Returns [(label, color, polys)]."""
    feats = wm._mapserver_features("outlooks/SPC_wx_outlks", 17 + day)
    by_dn = {}
    for f in feats:
        dn = int(f.get("properties", {}).get("dn") or 0)
        if dn <= 0:
            continue
        polys = wm._geojson_polys(f.get("geometry"))
        if polys:       # null/degenerate geometry -> no phantom legend entry
            by_dn.setdefault(dn, []).extend(polys)
    # 'SVR' prefix: these are ANY-SEVERE probabilities — on a tornado/hail/
    # wind chart a bare '30%' would read as a hazard-specific event prob SPC
    # never issued.
    return [(f"SVR {dn}%", _D48_COLORS.get(dn, "#E8963C"), polys)
            for dn, polys in sorted(by_dn.items())]


def _overlay_for_day(hazard, spc_day):
    """Official-guidance outlines for one hazard on one SPC day number.
    Every path is best-effort — a fetch failure means no overlay, never a
    failed chart. Returns [(label, color, polys)]."""
    try:
        if spc_day <= 2:
            if hazard in ("torn", "hail", "wind"):
                by_key, cat_table, _ov, _meta = \
                    wm.fetch_spc_prob_outlook(spc_day, hazard)
                return [(cat_table[k][0], cat_table[k][1], polys)
                        for k, polys in sorted(by_key.items())]
            if hazard == "any":     # no combined prob until day 3 — the
                by_key, _ct, _m, _v = \
                    wm.fetch_spc_convective_outlook(spc_day)
                polys = by_key.get("MRGL") or []       # raw (uncut) MRGL ring
                return [("MRGL+", "#66A159", polys)] if polys else []
            by_key, _ct, _m, _v = wm.fetch_spc_convective_outlook(spc_day)
            polys = by_key.get("TSTM") or []
            return [("TSTM", "#7FBF7F", polys)] if polys else []
        if spc_day == 3:
            if hazard == "thunder":
                by_key, _ct, _m, _v = wm.fetch_spc_convective_outlook(3)
                polys = by_key.get("TSTM") or []
                return [("TSTM", "#7FBF7F", polys)] if polys else []
            by_key, cat_table, _ov, _meta = wm.fetch_spc_prob_outlook(3, "prob")
            # Day 3 has only the combined product — 'SVR' prefix on the
            # hazard-specific charts (see _fetch_spc_day48).
            pfx = "" if hazard == "any" else "SVR "
            return [(pfx + cat_table[k][0], cat_table[k][1], polys)
                    for k, polys in sorted(by_key.items())]
        if 4 <= spc_day <= 8 and hazard != "thunder":
            return _fetch_spc_day48(spc_day)
    except Exception as e:              # noqa: BLE001 — overlays are garnish
        log.warning("SPC overlay day %d (%s) skipped: %s", spc_day, hazard, e)
    return []


def build_overlays(hazard, windows, want_spc=True):
    """Map each day-window index to its SPC overlay list. The SPC day number
    is derived from the WINDOW DATE, not the panel index, so a slightly stale
    GEFS cycle still lines its panels up with today's SPC products."""
    if not want_spc:
        return {}
    # SPC's day numbering rolls at the ~0600Z Day-1 issuance, NOT at UTC
    # midnight: between 00Z and 06Z the live "Day 1" product still covers
    # the convective day that STARTED yesterday 12Z. Anchoring "today" to
    # now-6h reproduces that roll (a bare .date() shifted every overlay one
    # panel early for a quarter of each day).
    today = (datetime.now(timezone.utc) - timedelta(hours=6)).date()
    out = {}
    cache = {}
    for i, w in enumerate(windows):
        spc_day = (w["start"].date() - today).days + 1
        if not 1 <= spc_day <= 8:
            continue
        key = (hazard, spc_day)
        if key not in cache:
            cache[key] = _overlay_for_day(hazard, spc_day)
        if cache[key]:
            out[i] = cache[key]
    if out:
        # The panels carry SPC's own outlines over the GEFS probabilities, so
        # the banner chip names both feeds, not just the ensemble cycle.
        wm.fb_banner.note_source('SPC DAY 1-8 OUTLOOKS')
    return out


def _draw_overlays(ax, overlays, frame, lw=2.0, labels=True, fontsize=8):
    """Outline official areas (dashed white understroke + colored line) with
    optional % tags at each polygon's representative point."""
    for label, color, polys in overlays:
        # buffer(0)-repaired SPC rings can come back as MultiPolygons —
        # explode before pathing (wm._shapely_to_path expects a Polygon).
        flat = [gg for g in polys for gg in getattr(g, "geoms", [g])]
        for g in flat:
            if frame is not None and not g.intersects(frame):
                continue
            ax.add_patch(PathPatch(
                wm._shapely_to_path(g), transform=ccrs.PlateCarree(),
                facecolor="none", edgecolor=color, linewidth=lw, zorder=5.2,
                path_effects=[pe.Stroke(linewidth=lw + 1.6, foreground="black"),
                              pe.Normal()]))
            if labels:
                try:
                    pt = g.representative_point()
                    ax.text(pt.x, pt.y, label, transform=ccrs.PlateCarree(),
                            fontsize=fontsize, color=color, fontweight="bold",
                            ha="center", va="center", zorder=5.3,
                            path_effects=[pe.Stroke(linewidth=2.2,
                                                    foreground="black"),
                                          pe.Normal()])
                except Exception:       # noqa: BLE001 — odd geometry
                    pass


# ------------------------------------------------------------- rendering ---

def _prob_fill(ax, data, day, style):
    """Filled member-fraction bands for one day on any GeoAxes."""
    grid = data["_probs_hz"][day]
    # NaN marks a day with no fitted calibration curve; comparing it would
    # warn, and it must read as "nothing to draw", not as zero.
    with np.errstate(invalid="ignore"):
        if not np.any(grid >= style["levels"][0]):
            return None
    levels = list(style["levels"]) + [101]
    return ax.contourf(data["lon"], data["lat"], grid, levels=levels,
                       colors=style["colors"], extend="neither", alpha=0.72,
                       transform=ccrs.PlateCarree(), zorder=2.2,
                       antialiased=True)


def _day_tag(window):
    return window["start"].strftime("%a %d %b")


def _meta_line(data, hazard):
    cyc = data["cycle"]
    if data.get("_calibrated"):
        cal = data.get("_cal") or {}
        return (f"GEFS {cyc:%Y%m%d %HZ} · {len(data['members'])} members · "
                f"fill = calibrated probability of a report within "
                f"{cal.get('radius_km', 40.2):.0f} km "
                f"(fit {cal.get('created', '?')[:10]}, "
                f"{gs.describe_criteria(hazard)})")
    # State the neighbourhood: the fill is an NMEP, so the number means
    # "within R of here", not "at this grid point". Without the radius the
    # percentage is not interpretable.
    r = (data.get("recipe") or {}).get("neighborhood_km") or gs.NEIGHBORHOOD_KM
    return (f"GEFS {cyc:%Y%m%d %HZ} · {len(data['members'])} members · "
            f"fill = % of members with a supportive environment within "
            f"{r:.0f} km ({gs.describe_criteria(hazard)})")


def _legend_handles(style, drawn_levels, overlays_present):
    handles = [mpatches.Patch(facecolor=mcolors.to_rgba(c, 0.72),
                              edgecolor=c, linewidth=1.4,
                              label=f"≥{lv}%")
               for lv, c in zip(style["levels"], style["colors"])
               if drawn_levels is None or lv in drawn_levels]
    if overlays_present:
        handles.append(mpatches.Patch(
            facecolor="none", edgecolor="white", linewidth=1.8,
            label="SPC official outlook (event prob)"))
    return handles


def _legend_title(data):
    # In calibrated mode the fill and the SPC outlines are the same quantity
    # for the first time, so the legend must stop implying they are not.
    return ("Report within 25 mi" if data.get("_calibrated")
            else "Members with supportive env.")


def _criteria_block(data, hazard):
    """The small print under the legend swatches."""
    lines, cur = [], ""
    for part in gs.describe_criteria(hazard).split(", "):
        cur = f"{cur}, {part}" if cur else part
        if len(cur) > 34:
            lines.append(cur + ",")
            cur = ""
    if cur:
        lines.append(cur)
    crit = "\n".join(lines).rstrip(",")
    if data.get("_calibrated"):
        cal = data.get("_cal") or {}
        return (f"Calibrated to SPC storm reports within\n"
                f"{cal.get('radius_km', 40.2):.0f} km "
                f"({cal.get('created', '?')[:10]} fit).\n"
                f"Underlying env. test (any 6-h step):\n{crit}")
    # The neighbourhood radius belongs next to the criteria, not buried: the
    # fill is an NMEP, so a percentage means "within R of here" and is not
    # interpretable without R.
    r = (data.get("recipe") or {}).get("neighborhood_km") or gs.NEIGHBORHOOD_KM
    return (f"Env. test (any 6-h step, 12Z–12Z day,\n"
            f"within {r:.0f} km of the point):\n{crit}")


def render_calendar(hazard, data, overlays_by_day):
    """The flagship: 14 CONUS day-panels (3 rows x 5 cols, last cell =
    legend/criteria) on one wide canvas."""
    style = data.get("_style_hz") or HAZARD_STYLE[hazard]
    windows = data["windows"]
    ndays = len(windows)

    # Panel geometry in INCHES first (exact PlateCarree aspect so the cyan
    # rims hug the maps), then the figure height follows the row count —
    # a --days N test chart is as dense as the 14-day flagship.
    ext = wm.EXTENT
    aspect = (ext[1] - ext[0]) / (ext[3] - ext[2])      # 1.95 for CONUS
    cols = 5
    rows = int(np.ceil((ndays + 1) / cols))              # +1 legend cell
    fig_w = 18.0
    side_in, gx_in, gy_in = 0.22, 0.14, 0.16
    head_in, bot_in = 1.18, 0.20
    pw_in = (fig_w - 2 * side_in - (cols - 1) * gx_in) / cols
    ph_in = pw_in / aspect
    fig_h = head_in + rows * ph_in + (rows - 1) * gy_in + bot_in
    fig = plt.figure(figsize=(fig_w, fig_h), facecolor=wm.FIG_BG_COLOR)

    x_l, x_r = side_in / fig_w, 1.0 - side_in / fig_w
    pw, ph = pw_in / fig_w, ph_in / fig_h
    gx, gy = gx_in / fig_w, gy_in / fig_h
    top = 1.0 - head_in / fig_h
    y0_row = [top - (r + 1) * ph - r * gy for r in range(rows)]

    axes = []
    for k in range(ndays):
        r, c = divmod(k, cols)
        axi = fig.add_axes([x_l + c * (pw + gx), y0_row[r], pw, ph],
                           projection=ccrs.PlateCarree())
        axi.set_extent(ext, crs=ccrs.PlateCarree())
        wm._inset_geo(axi, scale="50m")
        cf = _prob_fill(axi, data, k, style)
        _draw_overlays(axi, overlays_by_day.get(k, []), wm._extent_box(),
                       lw=1.1, labels=False)
        sp = axi.spines["geo"]
        sp.set_edgecolor(wm.GLASS_ACCENT)
        sp.set_linewidth(1.2)
        sp.set_zorder(10)
        sp.set_path_effects([pe.Stroke(linewidth=2.6, foreground="black"),
                             pe.Normal()])
        axi.text(0.025, 0.955, f"D{k + 1} · {_day_tag(windows[k])}",
                 transform=axi.transAxes, fontsize=8.0, color="white",
                 fontweight="bold", va="top", ha="left", zorder=11,
                 path_effects=[pe.Stroke(linewidth=2.2, foreground="black"),
                               pe.Normal()])
        if cf is None:
            # An empty panel because nothing was forecast and an empty panel
            # because no curve exists for that lead are opposite statements.
            blank = ("no calibration\nfor this lead"
                     if k in data.get("_uncal_days", []) else "quiet")
            axi.text(0.5, 0.47, blank, transform=axi.transAxes,
                     fontsize=8, color="#9AA0A6", style="italic",
                     ha="center", va="center", zorder=11,
                     path_effects=[pe.Stroke(linewidth=2.0,
                                             foreground="black"),
                                   pe.Normal()])
        axes.append(axi)

    # Legend / criteria cell in the last grid slot.
    r, c = divmod(ndays, cols)
    ax_leg = fig.add_axes([x_l + c * (pw + gx), y0_row[r], pw, ph])
    ax_leg.set_facecolor(wm.LAND_COLOR)
    for s in ax_leg.spines.values():
        s.set_edgecolor(wm.GLASS_ACCENT)
        s.set_linewidth(1.2)
    ax_leg.set_xticks([])
    ax_leg.set_yticks([])
    handles = _legend_handles(style, None, bool(overlays_by_day))
    leg = ax_leg.legend(handles=handles, loc="upper left", ncol=2,
                        facecolor=wm.LAND_COLOR, edgecolor="black",
                        labelcolor="white", fontsize=7.6, borderpad=0.6,
                        title=_legend_title(data), fancybox=True,
                        columnspacing=0.9, handlelength=1.3)
    leg.get_title().set_color("white")
    leg.get_title().set_fontsize(7.8)
    leg.get_title().set_fontweight("bold")
    wm.outline_legend(leg)
    # Comma-aware wrap — matplotlib's wrap= keys on figure width, not the
    # axes box, so long criteria (torn) would run under the cycle stamp.
    ax_leg.text(0.045, 0.40, _criteria_block(data, hazard),
                transform=ax_leg.transAxes, fontsize=6.4, color="#C9D4DC",
                va="top", ha="left")
    ax_leg.text(0.045, 0.045,
                f"GEFS {data['cycle']:%Y%m%d %HZ} · "
                f"{len(data['members'])} members",
                transform=ax_leg.transAxes, fontsize=6.8, color="white",
                fontweight="bold", va="bottom", ha="left")
    try:
        from fb_watermark import draw_map_watermark
        draw_map_watermark(ax_leg, frac=0.30, corner="br", zorder=1)
    except Exception:                   # noqa: BLE001
        pass

    # NOTE: draw_glass_map_header applies sector_title() itself — pass raw.
    # The banner's chip carries the GEFS cycle these probabilities came from —
    # the only official clock here, since the sub-bar shows the render time.
    wm.set_banner_stamp(f"GEFS RUN {data['cycle']:%H}Z")
    title = f"14-Day Severe Outlook — {style['title']}"
    if data.get("_calibrated"):
        title += " (Calibrated)"
    wm.draw_glass_map_header(fig, title,
                             datetime.now(timezone.utc).strftime(
                                 "%d %B %Y %H:%MZ"),
                             x0=x_l, width=x_r - x_l, badge_text="FROSTBYTE")

    buf = io.BytesIO()
    plt.savefig(buf, format="png", facecolor=fig.get_facecolor(), dpi=wm.FIG_DPI)
    plt.close(fig)
    buf.seek(0)
    out = os.path.join(wm.OUTPUT_DIR, wm.sector_filename(
        f"severe14_{hazard}_{data['cycle']:%Y%m%d%H}.png"))
    wm.save_map_buf(buf, out)
    return out


def render_day_frame(hazard, data, day, overlays, out_path=None):
    """Full-size single-day chart on the generate_outlook_map layout (the
    animation frame, but perfectly usable standalone)."""
    style = data.get("_style_hz") or HAZARD_STYLE[hazard]
    w = data["windows"][day]
    fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.55 / 11, 0.86, 9.46 / 11],
                      projection=ccrs.PlateCarree())
    ax.set_extent(wm.EXTENT, crs=ccrs.PlateCarree())

    wm.draw_geo_cyan(ax)

    gl = ax.gridlines(draw_labels=True, linewidth=1.0, color=wm.GRIDLINE_COLOR,
                      alpha=0.4, linestyle="--")
    gl.top_labels = False
    gl.right_labels = False
    gl.xlabel_style = wm.LABEL_STYLE
    gl.ylabel_style = wm.LABEL_STYLE
    _tray = wm.add_map_glass_tray(fig, ax)

    cf = _prob_fill(ax, data, day, style)
    drawn_levels = None
    if cf is not None:
        grid = data["_probs_hz"][day]
        drawn_levels = {lv for lv in style["levels"]
                        if np.any(grid >= lv)}
    _draw_overlays(ax, overlays, wm._extent_box(), lw=2.2, labels=True)

    wm.draw_interstates_from_shapefile(ax)
    wm.reset_label_anchors()
    wm.draw_major_cities(ax)

    handles = _legend_handles(style, drawn_levels, bool(overlays))
    if not handles:
        handles = [mpatches.Patch(facecolor=mcolors.to_rgba("gray", 0.3),
                                  edgecolor="gray", linewidth=1.5,
                                  label="No supportive environments")]
    leg = ax.legend(handles=handles, loc="lower right",
                    facecolor=wm.LAND_COLOR, edgecolor="black",
                    labelcolor="white", fontsize=10, fancybox=True,
                    title=f"{style['title']} — % of members")
    leg.get_title().set_color("white")
    leg.get_title().set_fontweight("bold")
    wm.outline_legend(leg)

    meta = (f"Day {day + 1}: {w['start']:%a %d %b %HZ} – "
            f"{w['end']:%a %d %b %HZ}\n{_meta_line(data, hazard)}")
    ax.text(0.008, 0.012, meta, transform=ax.transAxes, fontsize=8.5,
            color="white", fontweight="bold", va="bottom", ha="left",
            zorder=10,
            path_effects=[pe.Stroke(linewidth=2.4, foreground="black"),
                          pe.Normal()],
            bbox=dict(facecolor=wm.LAND_COLOR, edgecolor="black",
                      boxstyle="round,pad=0.35", alpha=0.85))

    # NOTE: draw_glass_map_header applies sector_title() itself — pass raw.
    wm.set_banner_stamp(f"GEFS RUN {data['cycle']:%H}Z")
    title = f"Severe Outlook Day {day + 1} — {style['title']}"
    if data.get("_calibrated"):
        title += " (Calibrated)"
    wm.draw_glass_map_header(fig, title,
                             datetime.now(timezone.utc).strftime(
                                 "%d %B %Y %H:%MZ"),
                             x0=0.08, width=0.86, tray=_tray,
                             badge_text="FROSTBYTE", ax=ax)

    buf = io.BytesIO()
    plt.savefig(buf, format="png", facecolor=fig.get_facecolor(), dpi=wm.FIG_DPI)
    plt.close(fig)
    buf.seek(0)
    if out_path is None:
        out_path = os.path.join(wm.OUTPUT_DIR, wm.sector_filename(
            f"severe14_{hazard}_d{day + 1:02d}_{data['cycle']:%Y%m%d%H}.png"))
    _prev_hook = wm.POST_SAVE_HOOK
    wm.POST_SAVE_HOOK = wm._crop_sides_and_rows
    try:
        wm.save_map_buf(buf, out_path)
    finally:
        wm.POST_SAVE_HOOK = _prev_hook
    return out_path


# --------------------------------------------------------------- drivers ---

def _prepare(hazard, data, cal=None):
    """Stash the hazard's (ndays, ny, nx) prob stack where the renderers
    expect it (keeps their signatures simple across hazards), applying the
    fitted calibration when one is supplied.

    Days whose lead group has no fitted curve are blanked, not left raw. A
    calendar mixing calibrated and uncalibrated panels under one legend would
    be actively misleading — the reader has no way to tell which is which, and
    the two differ by nearly an order of magnitude.
    """
    probs = data["probs"][hazard]
    data["_style_hz"] = dict(HAZARD_STYLE[hazard])
    data["_calibrated"] = False
    data["_uncal_days"] = []
    if cal is None:
        data["_probs_hz"] = probs
        return data

    import severe_calibrate as sc
    rid = (data.get("recipe") or {}).get("id")
    out = np.full(probs.shape, np.nan, np.float32)
    for d in range(probs.shape[0]):
        if sc.curve_for(cal, hazard, d + 1) is None:
            data["_uncal_days"].append(d)
            continue
        # force=True: main() already refused to enable calibrated mode on a
        # recipe mismatch, so a silent pass-through here would mislabel a raw
        # panel as calibrated.
        out[d] = sc.apply_field(probs[d], hazard, d + 1, cal,
                                recipe_id=rid, force=True)
    data["_probs_hz"] = out
    data["_calibrated"] = True
    style = data["_style_hz"]
    style["levels"] = list(CALIB_LEVELS)
    style["colors"] = list(style["colors"])[:len(CALIB_LEVELS)]
    while len(style["colors"]) < len(style["levels"]):    # thunder has only 5
        style["colors"].append(style["colors"][-1])
    return data


def _find_ffmpeg():
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                   # noqa: BLE001
        return None


def _finish_animation(frames_dir, frames, fps):
    """Same ANIM_* stdout manifest forecast_maps/sat emit — the GUI's
    flip-player contract."""
    mp4_path = ""
    exe = _find_ffmpeg()
    if not exe:
        print("ANIM_MP4_NOTE ffmpeg not found. Install ffmpeg, or: "
              "pip install imageio-ffmpeg", flush=True)
    else:
        mp4_path = os.path.join(frames_dir, "anim.mp4")
        try:
            h0, w0 = plt.imread(frames[0]).shape[:2]
            w0 -= w0 % 2
            h0 -= h0 % 2
            vf = (f"scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                  f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
        except Exception:               # noqa: BLE001
            vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        cmd = [exe, "-y", "-framerate", str(fps),
               "-i", os.path.join(frames_dir, "frame_%03d.png"),
               "-vf", vf, "-c:v", "libx264", "-crf", "18",
               "-pix_fmt", "yuv420p", mp4_path]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except Exception as e:          # noqa: BLE001
            err = (getattr(e, "stderr", "") or str(e)).strip()[-300:]
            print(f"ANIM_MP4_NOTE ffmpeg failed: {err}", flush=True)
            mp4_path = ""
    print(f"ANIM_FRAMES_DIR {os.path.abspath(frames_dir)}")
    print(f"ANIM_FRAME_COUNT {len(frames)}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {mp4_path or 'NONE'}", flush=True)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("hazard", choices=list(HAZARD_STYLE) + ["all"])
    p.add_argument("--animate", action="store_true",
                   help="day-by-day full-size frames + GUI manifest")
    p.add_argument("--fps", type=int, default=2)
    p.add_argument("--members", type=int, help="member cap (testing)")
    p.add_argument("--cycle", help="pin GEFS cycle YYYYMMDDHH")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--no-spc", action="store_true",
                   help="skip the official SPC overlay fetches")
    p.add_argument("--workers", type=int)
    p.add_argument("--calibrated", action="store_true",
                   help="plot the calibrated probability of a storm report "
                        "within 25 mi instead of the raw member fraction "
                        "(requires severe_calibrate.py fit)")
    p.add_argument("--calibration", help="path to a calibration.json")
    p.add_argument("--sector", choices=list(wm.SPC_SECTORS),
                   help="SPC mesoscale sector crop (default full CONUS)")
    a = p.parse_args()
    if a.animate and a.days < 2:
        p.error("--animate needs --days >= 2 (the GUI player refuses "
                "single-frame manifests)")
    # The GEFS grid is fetched on a fixed CONUS-with-margin box (gefs_severe),
    # so a sector only re-crops the VIEW: apply_sector re-targets wm.EXTENT,
    # which both renderers and the overlay clip read at call time.
    if a.sector:
        wm.apply_sector(a.sector)

    cyc = gs.resolve_cycle(a.cycle)
    print(f"GEFS cycle {cyc:%Y%m%d %HZ}", flush=True)

    def _prog(frac, label):
        # First 70% of the bar = the fetch; renders take the rest.
        print(f"PROGRESS {0.70 * frac:.3f} {label}", flush=True)

    gs.fetch_cycle(cyc, members=a.members, ndays=a.days, workers=a.workers,
                   progress=_prog)
    data = gs.hazard_probs(cyc, ndays=a.days, members=a.members)
    os.makedirs(wm.OUTPUT_DIR, exist_ok=True)

    # Validate the calibration ONCE, up front, and refuse rather than degrade.
    # A chart that silently falls back to the raw member fraction while still
    # being labelled calibrated is the worst possible outcome here: the two
    # differ by nearly an order of magnitude.
    cal = None
    if a.calibrated:
        import severe_calibrate as sc
        cal = sc.load(a.calibration or sc.CALIB_PATH)
        rid = data["recipe"]["id"]
        if cal is None:
            print("ERROR: no calibration file. Fit one first:\n"
                  "  python3 severe_calibrate.py fit", file=sys.stderr)
            return 2
        if not sc.is_usable(cal, rid):
            print(f"ERROR: the calibration on disk was fitted on recipe "
                  f"{cal.get('recipe_id')!r} but this product is {rid!r}, or "
                  f"it contains no fitted curves. Re-fit after banking cycles "
                  f"under the current recipe:\n"
                  f"  python3 severe_verify.py backfill --start ... --yes\n"
                  f"  python3 severe_calibrate.py fit", file=sys.stderr)
            return 2
        data["_cal"] = cal

    hazards = list(HAZARD_ORDER) if a.hazard == "all" else [a.hazard]
    n_jobs = len(hazards)
    for i, hz in enumerate(hazards):
        if cal is not None and not any(
                sc.curve_for(cal, hz, d + 1) for d in range(a.days)):
            # Every panel would read "no calibration" — emit nothing rather
            # than a blank chart the GUI would then preview as the result.
            print(f"skipping {hz}: no fitted curve at any lead "
                  f"(rarer hazards need far more banked cycles)", flush=True)
            continue
        _prepare(hz, data, cal)
        overlays = build_overlays(hz, data["windows"], want_spc=not a.no_spc)
        if a.animate:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            frames_dir = os.path.join(
                wm.OUTPUT_DIR, wm.sector_filename(f"anim_severe14_{hz}_{ts}"))
            os.makedirs(frames_dir, exist_ok=True)
            frames = []
            for d in range(len(data["windows"])):
                fp = os.path.join(frames_dir, f"frame_{d:03d}.png")
                render_day_frame(hz, data, d, overlays.get(d, []), fp)
                frames.append(fp)
                print(f"PROGRESS {0.70 + 0.30 * (d + 1) / a.days:.3f} "
                      f"day {d + 1}", flush=True)
            _finish_animation(frames_dir, frames, a.fps)
        else:
            render_calendar(hz, data, overlays)
            print(f"PROGRESS {0.70 + 0.30 * (i + 1) / n_jobs:.3f} "
                  f"{hz} chart", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
