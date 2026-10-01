#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""FrostByte — MOS Guidance: a station's statistical guidance, read against
the raw model it corrects and the METARs that have come in since.

Top half, a meteogram. Each panel draws three things for the same station:
the MOS (solid, with markers at its columns), the raw model's own surface
series (dashed), and the observations since issue (dots). Where the two
forecasts agree the guidance is confirming the model. Where they part,
the MOS is applying a correction it learned at this station. The dots show
which of the two is verifying so far.

Bottom half, the bulletin as issued: the rows in bulletin order, one column
per valid time, each cell tinted by what it means (temperature, probability,
flight category, amount). Columns that are already in the past are dimmed.

Any of the six text guidances fb_mos knows: MAV, MET, MEX, LAV (LAMP), NBS
and NBE. The raw model defaults to the guidance's parent (GFS for MAV/MEX,
NAM for MET, HRRR for the LAMP, GFS for the NBM) and can be changed or
turned off with --raw.

USAGE:
  python3 mos_guidance.py KDSM
  python3 mos_guidance.py KDSM --guidance NBS
  python3 mos_guidance.py DSM --guidance LAV --raw rap
  python3 mos_guidance.py KATL --guidance MEX --raw none --no-obs out.png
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
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle

import fb_mos
from forecast_meteogram import (
    GLASS_ACCENT, FIG_BG_COLOR, TEXT_OUTLINE, draw_frostbyte_header,
)
try:
    import fb_meteogram as fbm
except Exception:                                        # noqa: BLE001
    fbm = None
try:
    from fb_watermark import draw_map_watermark, draw_dynamic_background
except Exception:                                        # noqa: BLE001
    draw_map_watermark = draw_dynamic_background = None
try:
    import airportsdata
except Exception:                                        # noqa: BLE001
    airportsdata = None
try:
    import fb_paths
except Exception:                                        # noqa: BLE001
    fb_paths = None

log = logging.getLogger("mos_guidance")

PANEL_BG = '#20262F'
GRID = '#3A4450'
T_COLOR = '#FF6B6B'
TD_COLOR = '#6BCB77'
WIND_COLOR = '#00BFFF'
GUST_COLOR = '#FFC44D'
POP_COLOR = '#4D96FF'
TSTM_COLOR = '#C780FA'
QPF_COLOR = '#6BCB77'
SKY_COLOR = '#B8C4D6'
OBS_EDGE = 'white'
NOW_COLOR = '#FFFFFF'
FLIGHT_COLOR = {"VFR": '#2ECC71', "MVFR": '#3498DB', "IFR": '#E74C3C',
                "LIFR": '#C039C0'}

# MOS QPF categories (MAV, MET, MEX), inches: category -> (low, high). The
# top class is open-ended; None marks it.
QPF_CAT_IN = {0: (0.0, 0.0), 1: (0.01, 0.09), 2: (0.10, 0.24),
              3: (0.25, 0.49), 4: (0.50, 0.99), 5: (1.00, 1.99),
              6: (2.00, None)}

# Unit and category key under the table, per family.
_KEY_MOS = ("CIG category 1 <200 ft · 2 200–400 · 3 500–900 · 4 1000–1900 · "
            "5 2000–3000 · 6 3100–6500 · 7 6600–12000 · 8 >12000     "
            "VIS category 1 <½ mi · 2 ½–<1 · 3 1–<2 · 4 2–<3 · 5 3–5 · "
            "6 6 · 7 >6")
_QPF_CATS = "QPF category 1 .01–.09 in · 2 .10–.24 · 3 .25–.49 · 4 .50–.99 · "
_KEY_QPF = (_QPF_CATS + "5 ≥1.00 (Q06) or 1.00–1.99 (Q12) · 6 ≥2.00     "
            "WDR tens of degrees")
_KEY = {
    "MAV": (_KEY_MOS, _KEY_QPF + "     T06 thunderstorm / conditional "
            "severe, %"),
    "MET": (_KEY_MOS, _KEY_QPF + "     T06 thunderstorm / conditional "
            "severe, %"),
    "MEX": ("X/N daytime max / overnight min · WND speed, kt · T12/T24 "
            "thunderstorm, % · PZP/PSN/PRS conditional freezing / snow / "
            "mixed, %", _QPF_CATS + "5 1.00–1.99 · 6 ≥2.00"),
    "LAV": (_KEY_MOS + "     CCG/CVS conditional on precipitation",
            "PPO precip on the hour, % · PCO its yes/no · P01 one-hour PoP · "
            "LP1 lightning, % · CP1 convection, % · LC1/CC1 N/L/M/H · "
            "WDR tens of degrees"),
    "NBS": ("CIG, LCB, SLV, MHT hundreds of ft (−88 unlimited) · VIS tenths "
            "of a mile · Q06/Q12 hundredths of an inch · S06 tenths, I06 "
            "hundredths · WDR/TWD tens of degrees",
            "TSD/DSD/SSD/WSD/GSD/XND one standard deviation · IFC/IFV "
            "probability of IFR ceiling / visibility · PZR/PSN/PPL/PRA "
            "conditional type, % · SOL tens of W/m² · SWH ft"),
    "NBE": ("SLV hundreds of ft · Q12/Q24 hundredths of an inch · S12/S24 "
            "tenths, I12 hundredths · WDR tens of degrees",
            "TSD/DSD/SSD/WSD/GSD/XND one standard deviation · PZR/PSN/PPL/"
            "PRA conditional type, % · DUR hours of precipitation · SOL tens "
            "of W/m²"),
}


# ===========================================================================
# SMALL HELPERS
# ===========================================================================
def _pairs(times, values):
    """(times, values) with the missing cells dropped."""
    t, v = [], []
    for a, b in zip(times, values):
        if a is not None and b is not None and not isinstance(b, str):
            t.append(a)
            v.append(float(b))
    return t, v


def _first(pair):
    """'9/3' -> 9.0 (the thunderstorm half of a MAV T06 cell)."""
    if isinstance(pair, str):
        try:
            return float(pair.split("/")[0])
        except ValueError:
            return None
    return pair


def _clip(times, values, t0, t1):
    t, v = [], []
    for a, b in zip(times, values):
        if a is not None and t0 <= a <= t1:
            t.append(a)
            v.append(np.nan if b is None else b)
    return t, v


def _step(times):
    """The guidance's own column spacing in hours (the smallest gap)."""
    gaps = [(b - a).total_seconds() / 3600.0
            for a, b in zip(times, times[1:]) if a and b and b > a]
    return min(gaps) if gaps else 3.0


def _style_panel(ax, ylabel):
    ax.set_facecolor(PANEL_BG)
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT)
        sp.set_linewidth(1.6)
    ax.tick_params(colors='white', labelsize=9)
    ax.grid(True, color=GRID, linewidth=0.6, alpha=0.7)
    ax.set_ylabel(ylabel, color=GLASS_ACCENT, fontsize=11, fontweight='bold',
                  path_effects=TEXT_OUTLINE)


def _legend(ax, handles):
    if not handles:
        return
    if fbm is not None:
        fbm.caption_legend(ax, handles, [h.get_label() for h in handles],
                           fontsize=9, text_outline=TEXT_OUTLINE, y=1.03)
    else:
        ax.legend(handles=handles, loc='upper left', fontsize=9)


def _now_line(axes, now, t0, t1):
    if t0 <= now <= t1:
        for ax in axes:
            ax.axvline(now, color=NOW_COLOR, linewidth=1.3, alpha=0.7,
                       linestyle=(0, (2, 3)), zorder=5)


def _period_bars(ax, times, values, hours, color, alpha, label, **kw):
    """One bar per period ENDING at each valid time, `hours` wide."""
    t, v = _pairs(times, values)
    if not t:
        return None
    w = hours / 24.0
    x = [mdates.date2num(a) - w for a in t]
    return ax.bar(x, v, width=w, align='edge', color=color, alpha=alpha,
                  edgecolor=color, linewidth=1.0, label=label, **kw)


# ===========================================================================
# THE METEOGRAM
# ===========================================================================
def _temperature_panel(ax, B, raw, obs, t0, t1):
    b, rows = B, B["rows"]
    hs = []
    times = b["times"]
    nbm = b["guidance"] in ("NBS", "NBE")
    for code, sd_code, color, label in (("TMP", "TSD", T_COLOR, "Temperature"),
                                        ("DPT", "DSD", TD_COLOR, "Dewpoint")):
        t, v = _pairs(times, rows.get(code) or [])
        if not t:
            continue
        ax.plot(t, v, color=color, linewidth=2.6, marker='o', markersize=4.5,
                zorder=4)
        hs.append(Line2D([], [], color=color, linewidth=2.6, marker='o',
                         markersize=4.5, label=f"{b['guidance']} {label.lower()}"))
        if nbm:
            sd = rows.get(sd_code) or []
            lo, hi, ts = [], [], []
            for a, x, s in zip(times, rows.get(code) or [], sd):
                if a is not None and x is not None and s is not None:
                    ts.append(a)
                    lo.append(x - s)
                    hi.append(x + s)
            if ts:
                ax.fill_between(ts, lo, hi, color=color, alpha=0.16,
                                linewidth=0, zorder=2)
    if nbm and hs:
        hs.append(Patch(color=T_COLOR, alpha=0.3, label="±1σ (NBM)"))
    if raw:
        s = raw["series"]
        for key, color in (("tmpf", T_COLOR), ("dwpf", TD_COLOR)):
            t, v = _clip(s["times"], s[key], t0, t1)
            if t:
                ax.plot(t, v, color=color, linewidth=1.6, alpha=0.85,
                        linestyle=(0, (5, 3)), zorder=3)
        hs.append(Line2D([], [], color='white', linewidth=1.6,
                         linestyle=(0, (5, 3)), label=f"{raw['label']} raw"))
    if obs:
        for key, color in (("tmpf", T_COLOR), ("dwpf", TD_COLOR)):
            t = [o["time"] for o in obs if o.get(key) is not None]
            v = [o[key] for o in obs if o.get(key) is not None]
            if t:
                ax.scatter(t, v, s=26, facecolor=color, edgecolor=OBS_EDGE,
                           linewidth=0.9, zorder=6)
        hs.append(Line2D([], [], color='none', marker='o', markersize=6,
                         markerfacecolor='#999999', markeredgecolor=OBS_EDGE,
                         label="METAR"))
    # The daytime max and overnight min, where the bulletin puts them.
    for t, v, kind in b.get("maxmin") or []:
        up = kind == "max"
        color = '#FF8C5A' if up else '#7FC8FF'
        ax.scatter([t], [v], marker='^' if up else 'v', s=90, color=color,
                   edgecolor='white', linewidth=1.0, zorder=7)
        ax.annotate(f"{v:.0f}°", xy=(t, v), xytext=(0, 10 if up else -10),
                    textcoords='offset points', ha='center',
                    va='bottom' if up else 'top', color=color, fontsize=10.5,
                    fontweight='bold', path_effects=TEXT_OUTLINE, zorder=8)
    if b.get("maxmin"):
        hs.append(Line2D([], [], color='none', marker='^', markersize=8,
                         markerfacecolor='#FF8C5A', markeredgecolor='white',
                         label=f"{b['guidance']} max/min"))
    lo, hi = ax.get_ylim()
    ax.set_ylim(lo - 4, hi + 5)
    if fbm is not None and ax.get_ylim()[0] <= 32 <= ax.get_ylim()[1]:
        fbm.freezing_line(ax, text_outline=TEXT_OUTLINE)
    _legend(ax, hs)


def _wind_panel(ax, B, raw, obs, t0, t1):
    rows, times = B["rows"], B["times"]
    spd = rows.get("WSP") or rows.get("WND") or []
    gst = rows.get("GST") or rows.get("WGS") or []
    wdr = rows.get("WDR") or []
    hs = []
    t, v = _pairs(times, spd)
    top = max(v) if v else 10.0
    if t:
        ax.plot(t, v, color=WIND_COLOR, linewidth=2.4, marker='o',
                markersize=4, zorder=4)
        hs.append(Line2D([], [], color=WIND_COLOR, linewidth=2.4, marker='o',
                         markersize=4, label=f"{B['guidance']} wind (kt)"))
    tg, vg = _pairs(times, gst)
    if tg:
        ax.scatter(tg, vg, marker='D', s=26, color=GUST_COLOR,
                   edgecolor='black', linewidth=0.6, zorder=5)
        hs.append(Line2D([], [], color='none', marker='D', markersize=5,
                         markerfacecolor=GUST_COLOR, label=f"{B['guidance']} gust"))
        top = max(top, max(vg))
    if raw:
        s = raw["series"]
        tr, vr = _clip(s["times"], s["wspd_kt"], t0, t1)
        if tr:
            ax.plot(tr, vr, color=WIND_COLOR, linewidth=1.5, alpha=0.85,
                    linestyle=(0, (5, 3)), zorder=3)
            hs.append(Line2D([], [], color=WIND_COLOR, linewidth=1.5,
                             linestyle=(0, (5, 3)),
                             label=f"{raw['label']} raw 10 m"))
            top = max([top] + [x for x in vr if x == x])
    if obs:
        to = [o["time"] for o in obs if o.get("wspd") is not None]
        vo = [o["wspd"] for o in obs if o.get("wspd") is not None]
        if to:
            ax.scatter(to, vo, s=24, facecolor=WIND_COLOR, edgecolor=OBS_EDGE,
                       linewidth=0.9, zorder=6)
            top = max([top] + vo)
        tgo = [o["time"] for o in obs if o.get("wgst")]
        vgo = [o["wgst"] for o in obs if o.get("wgst")]
        if tgo:
            ax.scatter(tgo, vgo, s=26, facecolor='none', edgecolor=GUST_COLOR,
                       linewidth=1.2, zorder=6)
            top = max([top] + vgo)
        hs.append(Line2D([], [], color='none', marker='o', markersize=6,
                         markerfacecolor=WIND_COLOR, markeredgecolor=OBS_EDGE,
                         label="METAR"))
    ceiling = max(12.0, top * 1.55 + 4)
    ax.set_ylim(0, ceiling)
    # Direction as barbs along the top, at the guidance's own columns.
    xs, us, vs = [], [], []
    for a, d, s in zip(times, wdr, spd):
        if a is None or d is None or s is None:
            continue
        rad = math.radians(float(d) * 10.0)
        xs.append(mdates.date2num(a))
        us.append(-float(s) * math.sin(rad))
        vs.append(-float(s) * math.cos(rad))
    if xs:
        ax.barbs(xs, [ceiling * 0.84] * len(xs), us, vs, length=6.2,
                 color='white', linewidth=1.1, zorder=6,
                 path_effects=[pe.withStroke(linewidth=2.2,
                                             foreground='black')])
    _legend(ax, hs)


def _precip_panel(ax, B, raw, t0, t1):
    code, rows, times = B["guidance"], B["rows"], B["times"]
    hs = []
    nbm = code in ("NBS", "NBE")
    # PoP bars, finest period first.
    if code == "LAV":
        b = _period_bars(ax, times, rows.get("P01") or [], 1, POP_COLOR, 0.55,
                         "P01 (1 h PoP)", zorder=2)
        if b is not None:
            hs.append(b)
        t, v = _pairs(times, rows.get("PPO") or [])
        if t:
            ax.plot(t, v, color='#9FD0FF', linewidth=1.8, zorder=3)
            hs.append(Line2D([], [], color='#9FD0FF', linewidth=1.8,
                             label="PPO (on the hour)"))
        b6 = rows.get("P06") or []
        if any(x is not None for x in b6):
            b = _period_bars(ax, times, b6, 6, 'none', 1.0, "P06", zorder=3,
                             fill=False, hatch=None)
            if b is not None:
                for r in b:
                    r.set_edgecolor('#9FD0FF')
                    r.set_linestyle((0, (4, 2)))
                hs.append(Patch(facecolor='none', edgecolor='#9FD0FF',
                                linestyle='--', label="P06"))
    else:
        short = "P06" if any(x is not None for x in rows.get("P06") or []) \
            else "P12"
        hours = 6 if short == "P06" else 12
        b = _period_bars(ax, times, rows.get(short) or [], hours, POP_COLOR,
                         0.55, f"{short} ({hours} h PoP)", zorder=2)
        if b is not None:
            hs.append(b)
    # Thunder, the finest period the bulletin carries.
    for tcode, label in (("T03", "T03 thunder"), ("T06", "T06 thunder"),
                         ("LP1", "LP1 lightning"), ("T12", "T12 thunder")):
        vals = [_first(x) for x in rows.get(tcode) or []]
        t, v = _pairs(times, vals)
        if t:
            ax.plot(t, v, color=TSTM_COLOR, linewidth=2.0, marker='o',
                    markersize=3.5, zorder=4)
            hs.append(Line2D([], [], color=TSTM_COLOR, linewidth=2.0,
                             marker='o', markersize=3.5, label=label))
            break
    ax.set_ylim(0, 105)
    ax.set_yticks([0, 25, 50, 75, 100])

    # QPF on a twin axis in inches: NBM amounts as bars, MOS categories as
    # the range each class spans, the raw model's sum as a marker.
    qcode = next((c for c in ("Q06", "Q12") if any(
        x is not None for x in rows.get(c) or [])), None)
    tw = None
    top = 0.25
    if qcode:
        qh = 6 if qcode == "Q06" else 12
        tw = ax.twinx()
        tw.set_zorder(ax.get_zorder() + 1)
        tw.patch.set_visible(False)
        if nbm:
            amounts = [None if x is None else x / 100.0
                       for x in rows.get(qcode)]
            w = qh / 24.0 * 0.42
            t, v = _pairs(times, amounts)
            if t:
                x = [mdates.date2num(a) - qh / 24.0 / 2 - w / 2 for a in t]
                tw.bar(x, v, width=w, align='edge', color=QPF_COLOR,
                       alpha=0.85, edgecolor='black', linewidth=0.6, zorder=4)
                top = max([top] + v)
                hs.append(Patch(color=QPF_COLOR, label=f"{qcode} QPF (in)"))
        else:
            drew = False
            for a, cat in zip(times, rows.get(qcode)):
                if a is None or cat is None:
                    continue
                lo, hi = QPF_CAT_IN.get(int(cat), (None, None))
                if lo is None or cat == 0:
                    continue
                if hi is None or (qcode == "Q06" and int(cat) == 5):
                    hi = lo * 1.35
                xm = mdates.date2num(a) - qh / 24.0 / 2
                tw.plot([xm, xm], [lo, hi], color=QPF_COLOR, linewidth=7,
                        alpha=0.8, solid_capstyle='butt', zorder=4)
                tw.annotate(f"{int(cat)}", xy=(xm, hi), xytext=(0, 3),
                            textcoords='offset points', ha='center',
                            va='bottom', fontsize=8.5, fontweight='bold',
                            color=QPF_COLOR, path_effects=TEXT_OUTLINE)
                top = max(top, hi)
                drew = True
            if drew:
                hs.append(Line2D([], [], color=QPF_COLOR, linewidth=6,
                                 label=f"{qcode} category range (in)"))
        if raw:
            s = raw["series"]
            ends = [a for a, x in zip(times, rows.get(qcode)) if a and x is not None]
            sums = fb_mos.window_sums(s["times"], s["p01_in"], ends, qh)
            t, v = _pairs(ends, sums)
            if t:
                xm = [mdates.date2num(a) - qh / 24.0 / 2 for a in t]
                tw.scatter(xm, v, marker='X', s=60, color='white',
                           edgecolor='black', linewidth=0.8, zorder=6)
                top = max([top] + v)
                hs.append(Line2D([], [], color='none', marker='X',
                                 markersize=8, markerfacecolor='white',
                                 markeredgecolor='black',
                                 label=f"{raw['label']} raw {qh} h QPF"))
        tw.set_ylim(0, top * 1.25)
        tw.tick_params(colors=QPF_COLOR, labelsize=9)
        tw.set_ylabel("QPF (in)", color=QPF_COLOR, fontsize=10,
                      fontweight='bold', path_effects=TEXT_OUTLINE)
        for sp in tw.spines.values():
            sp.set_visible(False)
    _legend(ax, hs)


def _sky_panel(ax, B, raw, t0, t1):
    rows, times = B["rows"], B["times"]
    hs = []
    sky = rows.get("SKY") or []
    if not any(x is not None for x in sky):
        sky = [fb_mos.CLD_PCT.get(str(c).strip()) if c else None
               for c in rows.get("CLD") or []]
    t, v = _pairs(times, sky)
    if t:
        ax.plot(t, v, color=SKY_COLOR, linewidth=2.4, marker='o',
                markersize=4, zorder=4, drawstyle='default')
        lab = (f"{B['guidance']} sky cover" if rows.get("SKY") and any(
            x is not None for x in rows["SKY"]) else
            f"{B['guidance']} cloud class")
        hs.append(Line2D([], [], color=SKY_COLOR, linewidth=2.4, marker='o',
                         markersize=4, label=lab))
    if raw:
        s = raw["series"]
        tr, vr = _clip(s["times"], s["sky_pct"], t0, t1)
        if tr and any(x == x for x in vr):
            ax.plot(tr, vr, color=SKY_COLOR, linewidth=1.5, alpha=0.85,
                    linestyle=(0, (5, 3)), zorder=3)
            hs.append(Line2D([], [], color=SKY_COLOR, linewidth=1.5,
                             linestyle=(0, (5, 3)),
                             label=f"{raw['label']} raw (L/M/H layers)"))
    ax.set_ylim(-4, 104)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.set_yticklabels(["CLR", "FEW", "SCT", "BKN", "OVC"])
    _legend(ax, hs)


def _flight_ribbon(ax, B, obs, t0, t1):
    """Two strips: the guidance's flight category per column, the METARs'
    per report. Returns False when the guidance carries no CIG/VIS."""
    cats = fb_mos.guidance_flight_categories(B)
    if not cats:
        return False
    times = B["times"]
    step = _step(times)
    ax.set_facecolor(PANEL_BG)
    ax.set_ylim(0, 2)
    for i, (a, c) in enumerate(zip(times, cats)):
        if a is None or c is None:
            continue
        nxt = times[i + 1] if i + 1 < len(times) else a + timedelta(hours=step)
        prv = times[i - 1] if i > 0 else a - timedelta(hours=step)
        x0 = mdates.date2num(a - (a - prv) / 2)
        x1 = mdates.date2num(a + (nxt - a) / 2)
        ax.add_patch(Rectangle((x0, 1.06), x1 - x0, 0.86,
                               color=FLIGHT_COLOR[c], alpha=0.85, zorder=2,
                               linewidth=0))
    for i, o in enumerate(obs or []):
        c = o.get("fltcat")
        if c not in FLIGHT_COLOR:
            continue
        nxt = obs[i + 1]["time"] if i + 1 < len(obs) else \
            min(t1, o["time"] + timedelta(hours=1))
        ax.add_patch(Rectangle((mdates.date2num(o["time"]), 0.08),
                               mdates.date2num(nxt) - mdates.date2num(o["time"]),
                               0.86, color=FLIGHT_COLOR[c], alpha=0.85,
                               zorder=2, linewidth=0))
    ax.set_yticks([0.5, 1.5])
    ax.set_yticklabels(["METAR", B["guidance"]])
    ax.tick_params(colors='white', labelsize=9)
    for lab in ax.get_yticklabels():
        lab.set_color(GLASS_ACCENT)
        lab.set_fontweight('bold')
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT)
        sp.set_linewidth(1.6)
    ax.set_ylabel("Flight\ncategory", color=GLASS_ACCENT, fontsize=10,
                  fontweight='bold', path_effects=TEXT_OUTLINE)
    _legend(ax, [Patch(color=FLIGHT_COLOR[k], label=k)
                 for k in ("VFR", "MVFR", "IFR", "LIFR")])
    return True


# ===========================================================================
# THE BULLETIN TABLE
# ===========================================================================
_TEMP_ROWS = ("X/N", "TXN", "TMP", "DPT", "WBG")
_POP_ROWS = ("P01", "PPO", "P06", "P12", "P24", "PRA", "PZR", "PSN", "PPL",
             "POZ", "POS", "PZP", "PRS", "IFC", "IFV")
_TSTM_ROWS = ("T03", "T06", "T12", "T24", "LP1", "CP1")
_WIND_ROWS = ("WSP", "WND", "GST", "WGS", "TWS")
_QPF_ROWS = ("Q06", "Q12", "Q24")
_TEMP_CMAP = plt.get_cmap('RdYlBu_r')


def _cell_color(code, value, guidance):
    """(rgba or None) for one bulletin cell."""
    if value is None:
        return None
    if code in _TEMP_ROWS:
        return _TEMP_CMAP(min(1.0, max(0.0, (float(value) + 10.0) / 120.0)),
                          alpha=0.62)
    if code in _TSTM_ROWS:
        x = _first(value)
        if x is None:
            return None
        return mcolors.to_rgba(TSTM_COLOR, 0.08 + 0.72 * min(1.0, x / 60.0))
    if code in _POP_ROWS or code == "SKY":
        base = SKY_COLOR if code == "SKY" else POP_COLOR
        return mcolors.to_rgba(base, 0.06 + 0.66 * min(1.0, float(value) / 100.0))
    if code in _WIND_ROWS:
        return mcolors.to_rgba(WIND_COLOR, 0.05 + 0.6 * min(1.0, float(value) / 35.0))
    if code in _QPF_ROWS:
        if guidance in ("NBS", "NBE"):
            x = min(1.0, float(value) / 100.0)
        else:
            x = min(1.0, float(value) / 5.0)
        return mcolors.to_rgba(QPF_COLOR, 0.05 + 0.7 * x) if value else None
    if code in ("CIG", "CCG"):
        ft = fb_mos.ceiling_ft(guidance, value)
        c = fb_mos.flight_category(ft, None)
        return mcolors.to_rgba(FLIGHT_COLOR[c], 0.55) if c else None
    if code in ("VIS", "CVS"):
        c = fb_mos.flight_category(None, fb_mos.visibility_mi(guidance, value))
        return mcolors.to_rgba(FLIGHT_COLOR[c], 0.55) if c else None
    if code == "CLD":
        pct = fb_mos.CLD_PCT.get(str(value).strip())
        return None if pct is None else mcolors.to_rgba(SKY_COLOR, 0.08 + 0.5 * pct / 100.0)
    return None


def _cell_text(code, value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.replace(" ", "")
    if code in ("CIG", "LCB") and value <= -88:
        return "−88"
    if code == "WDR":
        return f"{value:02.0f}"           # the bulletin's own "01", "36"
    return f"{value:.0f}"


def draw_table(ax, B, now):
    """The bulletin, one row per element that has any value, one column per
    valid time. Returns the number of rows drawn."""
    rows = [(c, v) for c, v in B["rows"].items()
            if any(x is not None for x in v)]
    times = B["times"]
    n, m = len(rows), len(times)
    label_w = 1.5
    ax.set_xlim(0, label_w + m)
    ax.set_ylim(n + 2, 0)
    ax.axis('off')
    fig = ax.figure
    bb = ax.get_window_extent(fig.canvas.get_renderer())
    cell_w_pt = bb.width / (label_w + m) * 72.0 / fig.dpi
    cell_h_pt = bb.height / (n + 2) * 72.0 / fig.dpi
    fs = max(6.0, min(11.0, cell_w_pt * 0.36, cell_h_pt * 0.58))
    ax.add_patch(Rectangle((0, 0), label_w + m, n + 2, facecolor='#171C24',
                           edgecolor=GLASS_ACCENT, linewidth=1.6, zorder=0))

    # Header: the date over its first column of each day, the UTC hour.
    last_day = None
    for j, t in enumerate(times):
        x = label_w + j + 0.5
        if t is None:
            continue
        day = t.strftime("%a %d").upper()
        if day != last_day:
            ax.text(label_w + j + 0.08, 0.55, day, ha='left', va='center',
                    fontsize=fs * 0.92, color=GLASS_ACCENT, fontweight='bold',
                    path_effects=TEXT_OUTLINE, clip_on=True)
            if last_day is not None:
                ax.plot([label_w + j, label_w + j], [0.1, n + 1.95],
                        color=GLASS_ACCENT, linewidth=1.2, alpha=0.7, zorder=3)
            last_day = day
        ax.text(x, 1.5, f"{t:%H}", ha='center', va='center', fontsize=fs,
                color='white', fontweight='bold', path_effects=TEXT_OUTLINE)
    ax.text(0.12, 1.5, "UTC", ha='left', va='center', fontsize=fs,
            color=GLASS_ACCENT, fontweight='bold', path_effects=TEXT_OUTLINE)
    ax.plot([0, label_w + m], [2, 2], color=GLASS_ACCENT, linewidth=1.2)

    for i, (code, cells) in enumerate(rows):
        y = i + 2
        if i % 2:
            ax.add_patch(Rectangle((0, y), label_w + m, 1, facecolor='white',
                                   alpha=0.035, linewidth=0, zorder=0.5))
        ax.text(0.12, y + 0.5, code, ha='left', va='center', fontsize=fs,
                color=GLASS_ACCENT, fontweight='bold',
                path_effects=TEXT_OUTLINE)
        for j, (t, v) in enumerate(zip(times, cells)):
            if v is None:
                continue
            col = _cell_color(code, v, B["guidance"])
            if col is not None:
                ax.add_patch(Rectangle((label_w + j + 0.04, y + 0.06), 0.92,
                                       0.88, facecolor=col, linewidth=0,
                                       zorder=1))
            past = t is not None and t < now
            ax.text(label_w + j + 0.5, y + 0.52, _cell_text(code, v),
                    ha='center', va='center', fontsize=fs * (0.86 if
                    isinstance(v, str) and "/" in v else 1.0),
                    color='white', alpha=0.5 if past else 1.0,
                    fontweight='bold', path_effects=TEXT_OUTLINE, zorder=2)
    ax.plot([label_w, label_w], [0, n + 2], color=GLASS_ACCENT,
            linewidth=1.2, zorder=3)
    return n


# ===========================================================================
# THE FIGURE
# ===========================================================================
def _place(station, obs):
    for o in reversed(obs or []):
        if o.get("name"):
            return str(o["name"]).split(",")[0].strip()
    if airportsdata is not None:
        try:
            a = airportsdata.load('ICAO').get(station)
            if a:
                return a.get('name') or ""
        except Exception:                                # noqa: BLE001
            pass
    return ""


def station_latlon(station):
    if airportsdata is None:
        return None, None
    try:
        a = airportsdata.load('ICAO').get(station)
    except Exception:                                    # noqa: BLE001
        return None, None
    return (a['lat'], a['lon']) if a else (None, None)


def generate(bundle, output=None):
    B, raw, obs = bundle["bulletin"], bundle["raw"], bundle["obs"]
    station, lat, lon = bundle["station"], bundle["lat"], bundle["lon"]
    times = [t for t in B["times"] if t is not None]
    if not times:
        raise fb_mos.MOSError(f"{B['name']} for {station} has no valid times.")
    step = _step(times)
    t0 = min(times[0] - timedelta(hours=step), B["runtime"] or times[0])
    t1 = times[-1] + timedelta(hours=step * 0.5)
    now = datetime.now(timezone.utc)
    has_cats = bool(fb_mos.guidance_flight_categories(B))
    n_rows = sum(1 for v in B["rows"].values() if any(x is not None for x in v))

    # Heights in inches: four panels, the ribbon, the table (its rows set
    # it), and the gutters the caption legends ride in.
    panel_in = [3.9, 2.5, 2.7, 2.0] + ([0.8] if has_cats else [])
    table_in = 0.30 * (n_rows + 2)
    key_in = 0.55
    gutter_in = 0.62
    top_in, bottom_in = 0.35, 0.35
    fig_h = (sum(panel_in) + gutter_in * len(panel_in) + 0.55 + table_in
             + key_in + top_in + bottom_in)
    fig = plt.figure(figsize=(20, fig_h), facecolor=FIG_BG_COLOR)
    ratios = []
    for h in panel_in:
        ratios += [gutter_in, h]
    ratios += [0.85, table_in, key_in]
    gs = fig.add_gridspec(len(ratios), 1, height_ratios=ratios, hspace=0.0,
                          left=0.07, right=0.945, top=1 - top_in / fig_h,
                          bottom=bottom_in / fig_h)
    axes = []
    for k in range(len(panel_in)):
        ax = fig.add_subplot(gs[2 * k + 1], sharex=axes[0] if axes else None)
        axes.append(ax)
    ax_t, ax_w, ax_p, ax_s = axes[:4]
    ax_f = axes[4] if has_cats else None
    ax_tab = fig.add_subplot(gs[len(ratios) - 2])
    ax_key = fig.add_subplot(gs[len(ratios) - 1])
    ax_key.axis('off')
    # The top gutter holds the temperature panel's legend. fb_banner sizes
    # its clearance from axes and titles, not legends, so an empty axes over
    # the gutter is what keeps the banner off the legend.
    fig.add_subplot(gs[0]).axis('off')

    _style_panel(ax_t, "Temperature (°F)")
    _style_panel(ax_w, "Wind (kt)")
    _style_panel(ax_p, "Probability (%)")
    _style_panel(ax_s, "Sky cover")
    _temperature_panel(ax_t, B, raw, obs, t0, t1)
    _wind_panel(ax_w, B, raw, obs, t0, t1)
    _precip_panel(ax_p, B, raw, t0, t1)
    _sky_panel(ax_s, B, raw, t0, t1)
    if ax_f is not None:
        _flight_ribbon(ax_f, B, obs, t0, t1)

    for ax in axes:
        ax.set_xlim(t0, t1)
    if fbm is not None:
        if lat is not None and lon is not None:
            fbm.shade_night(axes, t0, t1, lat, lon)
        fbm.time_axis(axes, t0, t1, tz=timezone.utc,
                      text_outline=TEXT_OUTLINE, xlabel_ax=axes[-1])
    else:
        for ax in axes:
            ax.xaxis.set_major_formatter(mdates.DateFormatter('%d/%HZ'))
    _now_line(axes, now, t0, t1)
    for ax in axes[:-1]:
        ax.tick_params(axis='x', labelbottom=False)
    if B["runtime"] and t0 <= B["runtime"] <= t1:
        ax_t.annotate("issued", xy=(mdates.date2num(B["runtime"]), 1.0),
                      xycoords=ax_t.get_xaxis_transform(), xytext=(3, -12),
                      textcoords='offset points', fontsize=8.5,
                      color=GLASS_ACCENT, fontweight='bold',
                      path_effects=TEXT_OUTLINE)
        for ax in axes:
            ax.axvline(B["runtime"], color=GLASS_ACCENT, linewidth=1.0,
                       alpha=0.6, zorder=1.5)

    draw_table(ax_tab, B, now)
    k1, k2 = _KEY.get(B["guidance"], ("", ""))
    for y, text in ((0.72, k1), (0.22, k2)):
        ax_key.text(0.0, y, text, transform=ax_key.transAxes, ha='left',
                    va='center', fontsize=8.8, color=GLASS_ACCENT,
                    fontweight='bold', path_effects=TEXT_OUTLINE)

    # Header: which guidance, which run, and what it is being read against.
    place = _place(station, obs)
    title = f"{B['name']} ({B['guidance']}) — {station}" + \
        (f"  {place}" if place else "")
    parts = [f"{B['runtime']:%HZ %d %b %Y} run" if B["runtime"] else ""]
    if raw:
        where = raw["site"] or "?"
        if raw.get("distance_km") and raw["distance_km"] > 5 and \
                raw["site"] != station:
            where += f", {raw['distance_km']:.0f} km away"
        run = f"{raw['run']:%HZ}" if raw.get("run") else "?"
        tag = "" if raw["pinned"] else " (newest in; the MOS run is not)"
        parts.append(f"dashed = {raw['label']} raw {run} at {where}{tag}")
    else:
        parts.append("no raw model")
    parts.append(f"dots = {len(obs)} METARs since issue" if obs
                 else "no METARs since issue")
    parts.append("bulletin via Iowa Environmental Mesonet")
    draw_frostbyte_header(fig, title, x0=0.07, x1=0.945,
                          sub="   ·   ".join(p for p in parts if p))

    if draw_dynamic_background:
        try:
            draw_dynamic_background(fig, panels=axes)
        except Exception as e:                           # noqa: BLE001
            log.warning("background skipped: %s", e)
    if draw_map_watermark:
        try:
            draw_map_watermark(ax_t, frac=0.32, pad_frac=0.12)
        except Exception as e:                           # noqa: BLE001
            log.warning("watermark skipped: %s", e)

    if output is None:
        folder = fb_paths.output_dir() if fb_paths else \
            os.path.join("output", "mos_guidance")
        os.makedirs(folder, exist_ok=True)
        stamp = B["runtime"].strftime("%Y%m%d%H") if B["runtime"] else \
            now.strftime("%Y%m%d%H%M")
        output = os.path.join(folder, f"mos_{station}_{B['guidance']}_"
                                      f"{stamp}Z.png")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(output)), exist_ok=True)
    fig.savefig(output, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {output}", flush=True)
    return output


def main(argv=None):
    p = argparse.ArgumentParser(
        description="FrostByte MOS guidance: bulletin + MOS vs raw model vs "
                    "METARs.")
    p.add_argument("station", help="ICAO (KDSM, or DSM for a K site)")
    p.add_argument("output", nargs="?", default=None)
    p.add_argument("--guidance", default="MAV", type=str.upper,
                   choices=fb_mos.ORDER,
                   help="MAV, MET, MEX, LAV (LAMP), NBS or NBE")
    p.add_argument("--raw", default="parent",
                   help="parent (default), none, or "
                        + ", ".join(fb_mos.RAW_MODELS))
    p.add_argument("--runtime", default=None,
                   help="a past run, YYYY-MM-DDTHH:MM UTC (default: newest)")
    p.add_argument("--no-obs", action="store_true",
                   help="leave the METARs off")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    raw = a.raw.lower()
    if raw not in ("parent", "none") and raw not in fb_mos.RAW_MODELS:
        p.error(f"--raw must be parent, none or one of "
                f"{', '.join(fb_mos.RAW_MODELS)}")
    station = fb_mos.normalize_station(a.station)
    lat, lon = station_latlon(station)
    print(f"PROGRESS 0.10 Fetching {a.guidance} for {station}...", flush=True)
    try:
        bundle = fb_mos.guidance_bundle(station, a.guidance, raw,
                                        obs=not a.no_obs, runtime=a.runtime,
                                        lat=lat, lon=lon)
        r = bundle["raw"]
        if raw != "none" and r is None:
            print(f"⚠ No raw {fb_mos.default_raw(a.guidance) if raw == 'parent' else raw} "
                  f"BUFKIT series near {station}; drawing the MOS alone.",
                  flush=True)
        print("PROGRESS 0.60 Drawing...", flush=True)
        generate(bundle, a.output)
    except fb_mos.MOSError as e:
        print(f"❌ {e}", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
