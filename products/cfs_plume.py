"""FrostByte — CFSv2 seasonal plumes: Niño-3.4 ENSO forecast + point outlook.

The time-series half of the CFS suite. Where cfs_maps.py draws the seasonal
pattern, this draws the seasonal TRAJECTORY — the ensemble spread as the
product, the way gefs_plume_meteogram.py does for the next two weeks.

PRODUCTS:
  nino        Niño-3.4 (or 3 / 4 / 1+2) SST-anomaly plume: every member's track
              through the next nine months over the El Niño / La Niña
              thresholds, with the ensemble mean and the observed index leading
              into it. The standard ENSO forecast picture.
  meteogram   Point seasonal outlook at a station or lat/lon: monthly 2-m
              temperature and precipitation anomalies as ensemble bars with the
              member spread, plus the absolute values against the model's own
              normal.

WHY THE INDEX IS MODEL-RELATIVE. CFSv2 runs its equatorial cold tongue more
than a degree colder than the real ocean, so an index built by differencing the
model's SST against an OBSERVED normal would sit in permanent La Niña. Both
products difference every member against CFSv2's own 1992-2019 hindcast
climatology at that member's initialization month and lead, which is how CPC
builds the same plot. The observed index drawn as history comes from CPC's
ERSSTv5 Niño file on the observed 1991-2020 base — two different baselines
meeting at the initialization, which is noted on the chart rather than papered
over.

READ THE SPREAD, NOT THE MEAN. CFSv2 is known to over-amplify ENSO at long
lead: the plume's envelope is the honest part of the forecast and the mean's
peak amplitude is the part to discount. The chart says so on its face.

USAGE:
  python3 cfs_plume.py nino out.png [--box 3.4] [--members 16]
  python3 cfs_plume.py meteogram out.png --location KATL
  python3 cfs_plume.py meteogram out.png --location 34.16/-84.79 --members 12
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
import re
import sys
import logging
import argparse
from datetime import datetime, timezone

try:
    import fb_paths                        # noqa: F401  (eccodes/stdio setup)
except Exception:                                             # noqa: BLE001
    fb_paths = None

import numpy as np
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patheffects as path_effects
from matplotlib.patches import Patch
from matplotlib.lines import Line2D

import cfs_common as C
# House time-series chrome, the same imports climate_indices.py draws with, so
# the ENSO plume and the ENSO monitor sit in one visual family.
from forecast_meteogram import (
    GLASS_ACCENT, FIG_BG_COLOR, TEXT_OUTLINE,
    draw_frostbyte_header, style_legend,
)
from climate_indices import _style_ax, _outline_ticks, ELNINO, LANINA
try:
    from fb_watermark import draw_dynamic_background
except Exception:                                             # noqa: BLE001
    draw_dynamic_background = None

log = logging.getLogger("cfs_plume")
try:
    OUTPUT_DIR = fb_paths.output_dir("cfs_plume")
except Exception:                                             # noqa: BLE001
    OUTPUT_DIR = "output"

# CPC's observed Niño anomalies (1991-2020 base) — the history the forecast
# hands off from. Same file climate_indices.py's ENSO monitor reads.
NINO_OBS = ("https://www.cpc.ncep.noaa.gov/data/indices/"
            "ersst5.nino.mth.91-20.ascii")
# Column of the anomaly for each box in that file (0-based).
_OBS_COL = {'1+2': 3, '3': 5, '4': 7, '3.4': 9}

# The WEEKLY index, same 1991-2020 base, updated every Monday. The monthly file
# above only gains a value once a calendar month closes and ERSSTv5 is rebuilt
# in the first week of the NEXT month, so through most of a month the observed
# line ends five-plus weeks back while the forecast beside it is hours old. That
# gap is not cosmetic: it makes the forecast's first point read as a jump away
# from observations when the ocean has usually already moved most of the way
# there. The weekly series closes the handoff to about a week.
NINO_OBS_WEEKLY = "https://www.cpc.ncep.noaa.gov/data/indices/wksst9120.for"
# COLUMN ORDER DIFFERS FROM THE MONTHLY FILE. Monthly runs 1+2, 3, 4, 3.4 (3.4
# last); weekly runs 1+2, 3, 34, 4 (3.4 THIRD). Indices here are the pair index,
# not the token index, because the weekly rows cannot be split on whitespace.
_OBS_PAIR_WEEKLY = {'1+2': 0, '3': 1, '3.4': 2, '4': 3}
WEEKLY_COLOR = '#5FD3F3'

MEAN_COLOR = '#FFD166'
MEMBER_COLOR = '#7FB3D5'

# What the house banner reserves at the top of a whole-figure product: its own
# height plus the gap it keeps under itself (fb_banner.default_h_in + gap_in).
# Content that pokes above the ceiling this implies makes the banner grow the
# FIGURE instead of fitting into it, and the growth shows up as dead
# background rather than as anything obviously wrong.
BANNER_IN = 1.41


def _content_ceiling(fig, margin=0.012):
    """Highest figure-fraction y that content may occupy before the banner
    starts growing the figure under it."""
    return 1.0 - BANNER_IN / float(fig.get_size_inches()[1]) - margin


def fetch_observed(box='3.4', months=12):
    """Recent observed monthly anomalies for `box` as (dates, values). Non-fatal:
    the plume is a forecast product and still stands without its history."""
    try:
        txt = requests.get(NINO_OBS, timeout=40,
                           headers={'User-Agent': 'FrostByte-CFS/1.0'}).text
    except Exception as e:                                    # noqa: BLE001
        log.info("observed Niño history unavailable (%s)", type(e).__name__)
        return [], np.array([])
    col = _OBS_COL[box]
    dates, vals = [], []
    for line in txt.splitlines():
        p = line.split()
        if len(p) <= col or not p[0].isdigit():
            continue
        try:
            dates.append(datetime(int(p[0]), int(p[1]), 15))
            vals.append(float(p[col]))
        except ValueError:
            continue
    return dates[-months:], np.array(vals[-months:])


_WEEK_RE = re.compile(r'^\s*(\d{2}[A-Z]{3}\d{4})\s+(.*)$')
_NUM_RE = re.compile(r'-?\d+\.\d+')


def parse_weekly(text, box='3.4'):
    """CPC weekly Niño rows -> (dates, anomalies) for `box`.

    The columns CANNOT be split on whitespace. A negative anomaly is printed
    flush against the SST it follows — '23.1-0.8' is two numbers, not one — so
    a whitespace split silently yields four tokens instead of eight and every
    box after the first reads the wrong column. Pulling signed floats out with
    a regex handles both spellings, and the pair count is checked so a format
    change fails loudly instead of plotting a shifted series."""
    want = _OBS_PAIR_WEEKLY[box]
    dates, vals = [], []
    for line in text.splitlines():
        m = _WEEK_RE.match(line)
        if not m:
            continue
        try:
            when = datetime.strptime(m.group(1), "%d%b%Y")
        except ValueError:
            continue
        nums = _NUM_RE.findall(m.group(2))
        if len(nums) < 2 * (want + 1):
            continue
        dates.append(when)
        vals.append(float(nums[2 * want + 1]))       # (SST, SSTA) pairs
    return dates, np.array(vals)


def fetch_observed_weekly(box='3.4', weeks=20):
    """Recent weekly observed anomalies as (dates, values). Non-fatal: the
    plume still stands on the monthly history if this is unreachable."""
    try:
        txt = requests.get(NINO_OBS_WEEKLY, timeout=40,
                           headers={'User-Agent': 'FrostByte-CFS/1.0'}).text
    except Exception as e:                                    # noqa: BLE001
        log.info("weekly Niño history unavailable (%s)", type(e).__name__)
        return [], np.array([])
    d, v = parse_weekly(txt, box)
    return d[-weeks:], v[-weeks:]


def _target_dates(targets):
    """'YYYYMM' list -> mid-month datetimes, which is where a monthly mean
    belongs on a time axis."""
    return [datetime(int(str(t)[:4]), int(str(t)[4:6]), 15) for t in targets]


# ===========================================================================
# NIÑO PLUME
# ===========================================================================
def render_nino(box='3.4', members=16, cycle=None, output=None, history=12):
    cycle = cycle or C.resolve_cycle()
    targets, series, meta = C.nino_series(box=box, want=members, cycle=cycle)
    if not series:
        raise RuntimeError("No CFS members returned a Niño index.")
    x = _target_dates(targets)

    fig = plt.figure(figsize=(15, 9.0), facecolor=FIG_BG_COLOR)
    # THE LAYOUT IS BUDGETED AGAINST THE BANNER, not eyeballed. draw_top_banner
    # measures the highest AXES on the figure and, if the banner won't fit above
    # it, grows the FIGURE and scales everything down — which shows up as a band
    # of dead background rather than as anything obviously broken. So the panel
    # top stays under _content_ceiling(), and the background texture is painted
    # AFTER the header (see the end of this function), because its full-figure
    # [0,0,1,1] axes would otherwise read as content up to y=1 and guarantee the
    # growth every single time.
    ax = fig.add_axes([0.075, 0.10, 0.885, 0.675])            # top = 0.775
    _style_ax(ax)

    # Event bands first, so every line is read against them. Drawn in AXES
    # coordinates on the y side: an axhspan out to ±99 would hand the autoscaler
    # a ±99 data range and squash the whole plume into a hairline at zero.
    ax.axhspan(ELNINO, 99, color='#C0392B', alpha=0.13, zorder=0)
    ax.axhspan(-99, LANINA, color='#2E86C1', alpha=0.13, zorder=0)
    ax.axhline(0, color='#8899AA', linewidth=1.0, zorder=0.5)
    for y, lbl, col in ((ELNINO, 'El Niño (+0.5)', '#E74C3C'),
                        (LANINA, 'La Niña (−0.5)', '#5DADE2')):
        ax.axhline(y, color=col, linewidth=1.2, linestyle='--', alpha=0.9,
                   zorder=0.6)
        ax.text(0.004, y, f" {lbl}", transform=ax.get_yaxis_transform(),
                color=col, fontsize=9.5, fontweight='bold', va='bottom',
                ha='left', zorder=3, path_effects=TEXT_OUTLINE)

    # Observed history, then the plume it hands off to. Two cadences on one
    # baseline: the monthly series carries the long history, the weekly tail
    # carries the last few months up to within a week of the run.
    hx, hv = fetch_observed(box, months=history)
    if len(hx):
        ax.plot(hx, hv, color='white', linewidth=2.6, zorder=4,
                path_effects=[path_effects.Stroke(linewidth=4.2,
                                                  foreground='black'),
                              path_effects.Normal()])
        ax.plot(hx, hv, 'o', color='white', markersize=4.5,
                markeredgecolor='black', zorder=4.1)
    wx, wv = fetch_observed_weekly(box, weeks=20)
    if len(wx):
        ax.plot(wx, wv, color=WEEKLY_COLOR, linewidth=2.0, zorder=4.2,
                path_effects=[path_effects.Stroke(linewidth=3.6,
                                                  foreground='black'),
                              path_effects.Normal()])
        ax.plot(wx[-1], wv[-1], 'o', color=WEEKLY_COLOR, markersize=6.5,
                markeredgecolor='black', zorder=4.3)
        # Label the newest week: it is the number the forecast's first point
        # should be read against, and it is the one the monthly line cannot show.
        ax.annotate(f"{wv[-1]:+.1f}", (wx[-1], wv[-1]),
                    textcoords='offset points', xytext=(0, 11), ha='center',
                    fontsize=8.5, color=WEEKLY_COLOR, fontweight='bold',
                    path_effects=TEXT_OUTLINE, zorder=4.4)

    # Every member as its own track. A member that only runs three months
    # simply stops — no padding, no interpolation across a gap it never had.
    stack = []
    for (init, mem), vals in sorted(series.items()):
        xs = [d for d, t in zip(x, targets) if t in vals]
        ys = [vals[t] for t in targets if t in vals]
        if len(ys) < 2:
            continue
        ax.plot(xs, ys, color=MEMBER_COLOR, linewidth=1.0, alpha=0.55, zorder=2)
        stack.append([vals.get(t, np.nan) for t in targets])
    arr = np.array(stack, dtype='float64')
    mean = np.nanmean(arr, axis=0)
    lo = np.nanmin(arr, axis=0)
    hi = np.nanmax(arr, axis=0)
    n_by_lead = np.sum(np.isfinite(arr), axis=0)

    ax.fill_between(x, lo, hi, color=MEMBER_COLOR, alpha=0.18, zorder=1.5)
    ax.plot(x, mean, color=MEAN_COLOR, linewidth=3.2, zorder=5,
            path_effects=[path_effects.Stroke(linewidth=5.0, foreground='black'),
                          path_effects.Normal()])
    ax.plot(x, mean, 'o', color=MEAN_COLOR, markersize=6.5,
            markeredgecolor='black', zorder=5.1)

    # Value labels on the ensemble mean — a plume gets read for numbers as
    # often as for shape.
    for xi, mi in zip(x, mean):
        if np.isfinite(mi):
            ax.annotate(f"{mi:+.1f}", (xi, mi), textcoords='offset points',
                        xytext=(0, 11), ha='center', fontsize=8.5,
                        color=MEAN_COLOR, fontweight='bold',
                        path_effects=TEXT_OUTLINE, zorder=5.2)

    # The initialization line: history left, forecast right.
    ax.axvline(cycle.replace(tzinfo=None), color=GLASS_ACCENT, linewidth=1.6,
               linestyle=':', alpha=0.9, zorder=3)
    ax.text(cycle.replace(tzinfo=None), 0.985, ' forecast →',
            transform=ax.get_xaxis_transform(), color=GLASS_ACCENT,
            fontsize=9.5, fontweight='bold', va='top', ha='left',
            path_effects=TEXT_OUTLINE, zorder=3)

    ax.set_ylabel(f"Niño-{box} SST anomaly (°C)", color=GLASS_ACCENT,
                  fontsize=12, fontweight='bold', path_effects=TEXT_OUTLINE)
    ax.set_xlim(min(hx) if len(hx) else x[0], x[-1])
    # Explicit y range, because the event bands above run to ±99 to fill the
    # panel. Always shows both thresholds so a near-neutral forecast still reads
    # against the ENSO scale rather than filling the panel with noise.
    allv = np.concatenate([arr[np.isfinite(arr)].ravel(),
                           hv[np.isfinite(hv)] if len(hv) else np.array([]),
                           wv[np.isfinite(wv)] if len(wv) else np.array([])])
    lo_y = min(float(np.min(allv)) if allv.size else -1.0, LANINA - 0.3)
    hi_y = max(float(np.max(allv)) if allv.size else 1.0, ELNINO + 0.3)
    pad = 0.16 * max(hi_y - lo_y, 1.0)
    ax.set_ylim(lo_y - pad, hi_y + pad * 1.35)   # extra headroom for the labels
    import matplotlib.dates as mdates
    ax.xaxis.set_major_locator(mdates.MonthLocator())
    ax.xaxis.set_major_formatter(mdates.DateFormatter('%b\n%Y'))

    handles = [Line2D([], [], color=MEAN_COLOR, linewidth=3.0,
                      label=f"CFSv2 ensemble mean (n={int(n_by_lead.max())}"
                            f"→{int(n_by_lead.min())})"),
               Line2D([], [], color=MEMBER_COLOR, linewidth=1.4,
                      label="individual members"),
               Patch(facecolor=MEMBER_COLOR, alpha=0.25,
                     label="member envelope")]
    if len(wx):
        handles.insert(0, Line2D([], [], color=WEEKLY_COLOR, linewidth=2.2,
                                 label=f"observed weekly, to {wx[-1]:%d %b}"))
    if len(hx):
        handles.insert(0, Line2D([], [], color='white', linewidth=2.6,
                                 label="observed monthly (ERSSTv5)"))
    style_legend(ax.legend(handles=handles, loc='upper left', fontsize=10,
                           framealpha=0.85))

    title = (f"CFSv2 Niño-{box} Forecast Plume — init {cycle:%d %b %Y %HZ}")
    draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.945,
                          sub=f"members {n_by_lead[0]} at lead 0 → "
                              f"{n_by_lead[-1]} at lead {len(targets) - 1}")
    # Hard-wrapped, not wrap=True: matplotlib's auto-wrap ignores the bbox and
    # runs the chip off the figure at this length.
    note = (f"anomalies vs CFSv2's own {C.CLIM_YEARS} hindcast climatology — "
            f"model-relative, because the model's cold tongue runs ~1 °C cold "
            f"and an observed normal would bias this low\n"
            f"observed on the CPC 1991–2020 base — monthly ERSSTv5 for history, "
            f"weekly for the tail (the monthly file runs ~5 weeks behind)  |  "
            f"CFSv2 over-amplifies ENSO at long lead: read the envelope, "
            f"discount the peak")
    # Two lines at 8.2 pt with the box padding run ~0.045 of a 9-inch figure,
    # so the chip is anchored that far under the ceiling.
    fig.text(0.075, _content_ceiling(fig) - 0.045, note,
             fontsize=8.2, color='white', fontweight='bold',
             va='bottom', ha='left', zorder=10, linespacing=1.5,
             path_effects=[path_effects.Stroke(linewidth=2.4,
                                               foreground='black'),
                           path_effects.Normal()],
             bbox=dict(facecolor='#20262F', edgecolor='black',
                       boxstyle='round,pad=0.35', alpha=0.85))
    # Background LAST, margins only: the panel already carries its own facecolor
    # and the shaded El Niño / La Niña bands, and texturing over those would
    # mottle the very thing the eye reads amplitude against.
    if draw_dynamic_background is not None:
        try:
            draw_dynamic_background(fig, panels=None)
        except Exception:                                     # noqa: BLE001
            pass
    _outline_ticks(fig, ax)
    return _save(fig, output or os.path.join(
        OUTPUT_DIR, f"cfs_nino{box.replace('.', '')}.png"))


# ===========================================================================
# POINT SEASONAL METEOGRAM
# ===========================================================================
def render_meteogram(location, members=16, cycle=None, output=None):
    from gefs_plume_meteogram import parse_location
    lat, lon, label = parse_location(location)
    cycle = cycle or C.resolve_cycle()

    panels = []
    for field in ('t2m', 'prate'):
        targets, series, _meta = C.point_series(field, lat, lon, want=members,
                                                cycle=cycle)
        arr = np.array([[vals.get(t, (np.nan, np.nan))[0] for t in targets]
                        for vals in series.values()], dtype='float64')
        absa = np.array([[vals.get(t, (np.nan, np.nan))[1] for t in targets]
                         for vals in series.values()], dtype='float64')
        panels.append((field, targets, arr, absa))

    fig = plt.figure(figsize=(15, 10.5), facecolor=FIG_BG_COLOR)
    # Budgeted against the banner ceiling (see _content_ceiling): the two
    # panels and the gap between them fill everything from the bottom margin up
    # to it, so no band of empty background is left over. GAP is the top
    # panel's own two-line month labels; BOT is the bottom panel's.
    top = _content_ceiling(fig) - 0.030                        # under the chip
    BOT, GAP = 0.075, 0.075
    h = (top - BOT - GAP) / 2.0
    axes = [fig.add_axes([0.085, BOT + h + GAP, 0.875, h]),
            fig.add_axes([0.085, BOT, 0.875, h])]

    for ax, (field, targets, arr, absa) in zip(axes, panels):
        _style_ax(ax)
        x = np.arange(len(targets))
        mean = np.nanmean(arr, axis=0)
        lo, hi = np.nanmin(arr, axis=0), np.nanmax(arr, axis=0)
        # Bars for the ensemble-mean anomaly, colored by sign in the field's own
        # convention (warm/cold for temperature, wet/dry for precipitation).
        pos, neg = (('#E74C3C', '#5DADE2') if field == 't2m'
                    else ('#48A868', '#B08D57'))
        ax.bar(x, mean, width=0.62, zorder=2,
               color=[pos if v >= 0 else neg for v in mean],
               edgecolor='black', linewidth=0.8)
        # Member spread as a whisker over each bar: the spread is the forecast.
        ax.vlines(x, lo, hi, color='white', linewidth=1.6, zorder=3,
                  path_effects=[path_effects.Stroke(linewidth=3.0,
                                                    foreground='black'),
                                path_effects.Normal()])
        ax.plot(x, lo, '_', color='white', markersize=11, zorder=3.1)
        ax.plot(x, hi, '_', color='white', markersize=11, zorder=3.1)
        ax.axhline(0, color='#8899AA', linewidth=1.2, zorder=1)

        for xi, mi, hii in zip(x, mean, hi):
            if np.isfinite(mi):
                ax.annotate(f"{mi:+.1f}", (xi, hii), textcoords='offset points',
                            xytext=(0, 7), ha='center', fontsize=9,
                            color='white', fontweight='bold',
                            path_effects=TEXT_OUTLINE, zorder=4)

        unit = C.FIELDS[field]['unit']
        name = ('2-m Temperature' if field == 't2m' else 'Precipitation Rate')
        ax.set_ylabel(f"{name} anomaly ({unit})", color=GLASS_ACCENT,
                      fontsize=11.5, fontweight='bold',
                      path_effects=TEXT_OUTLINE)
        ax.set_xticks(x)
        ax.set_xticklabels([C.month_label(t).replace(' ', '\n') for t in targets],
                           fontsize=9.5, color='white', fontweight='bold')
        ax.set_xlim(-0.6, len(targets) - 0.4)
        # Headroom for the value labels over the whiskers.
        span = np.nanmax(np.abs(np.concatenate([lo, hi]))) or 1.0
        ax.set_ylim(-1.35 * span, 1.45 * span)
        # The model's own normal for the same months, as a second read: an
        # anomaly is easier to act on next to the absolute it departs from.
        norm = np.nanmean(absa, axis=0) - mean
        for xi, nv in zip(x, norm):
            if np.isfinite(nv):
                ax.annotate(f"normal {nv:.1f}", (xi, -1.28 * span),
                            ha='center', fontsize=7.6, color='#9AA6B2',
                            fontweight='bold', path_effects=TEXT_OUTLINE,
                            zorder=4)

    # Members per lead, not a single total: the ensemble thins as the lead grows
    # (only 00Z member 01 runs nine months), and a flat "13 members" would
    # oversell the far end of the outlook.
    per_lead = np.sum(np.isfinite(panels[0][2]), axis=0)
    n_txt = (f"{int(per_lead.max())} members" if per_lead.min() == per_lead.max()
             else f"{int(per_lead.max())}→{int(per_lead.min())} members")
    loc_txt = label or f"{lat:.2f}, {lon:.2f}"
    title = f"CFSv2 Seasonal Outlook — {loc_txt}"
    draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.945,
                          sub=f"init {cycle:%d %b %Y %HZ}  ·  {n_txt}  ·  "
                              f"monthly means to lead {len(panels[0][1]) - 1}")
    fig.text(0.085, _content_ceiling(fig) - 0.021,
             f"monthly-mean anomalies vs CFSv2's own {C.CLIM_YEARS} hindcast "
             f"climatology at 1° · bar = ensemble mean, whisker = member range "
             f"· first month is partial (init month)",
             fontsize=8.4, color='white', fontweight='bold', va='bottom',
             ha='left', zorder=10,
             path_effects=[path_effects.Stroke(linewidth=2.4,
                                               foreground='black'),
                           path_effects.Normal()],
             bbox=dict(facecolor='#20262F', edgecolor='black',
                       boxstyle='round,pad=0.35', alpha=0.85))
    # Background LAST — before the header it reads as full-height content and
    # makes the banner grow the figure (see render_nino).
    if draw_dynamic_background is not None:
        try:
            draw_dynamic_background(fig, panels=None)
        except Exception:                                     # noqa: BLE001
            pass
    _outline_ticks(fig, *axes)
    tag = (label or f"{lat:.2f}_{lon:.2f}").replace('/', '_')
    return _save(fig, output or os.path.join(OUTPUT_DIR,
                                             f"cfs_seasonal_{tag}.png"))


def _save(fig, out):
    os.makedirs(os.path.dirname(os.path.abspath(out)) or '.', exist_ok=True)
    plt.savefig(out, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte CFSv2 seasonal plumes.")
    p.add_argument('product', choices=('nino', 'meteogram'))
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--box', default='3.4', choices=list(C.NINO_BOXES),
                   help="Niño region (default 3.4)")
    p.add_argument('--location', default=None,
                   help="meteogram: ICAO (KATL) or lat/lon (34.16/-84.79)")
    p.add_argument('--members', type=int, default=16)
    p.add_argument('--run', default=None, help="pin the cycle, YYYYMMDDHH")
    args = p.parse_args(argv)

    cycle = C.resolve_cycle(args.run)
    if args.product == 'nino':
        out = render_nino(box=args.box, members=args.members, cycle=cycle,
                          output=args.output)
    else:
        if not args.location:
            raise SystemExit("meteogram needs --location (ICAO or lat/lon)")
        out = render_meteogram(args.location, members=args.members,
                               cycle=cycle, output=args.output)
    print(f"✅ Saved: {out}")
    return out


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
