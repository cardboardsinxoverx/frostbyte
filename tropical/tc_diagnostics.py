#!/usr/bin/env python3
"""
tc_diagnostics.py -- FrostByte tropical-cyclone environmental / intensity diagnostics
=====================================================================================

Two themed time-series products for a tropical cyclone, in the FrostByte look:

  consensus <STORMID>   Satellite intensity-consensus chart -- UW-CIMSS ADT / SATCON /
                        DPRINT / DMINT estimates plotted against the official best-track
                        (NHC / CPHC / JTWC by basin), with DPRINT/DMINT 25/75% envelopes.

  shear <STORMID>       Vertical-wind-shear trend -- deep-layer (200-850 hPa) and
                        mid-layer (500-850 hPa) shear computed from GFS over the storm
                        center, with best-track intensity (twin axis), storm-motion
                        barbs, and the live UW-CIMSS shear snapshot as a validation dot.

Data sources (all public, no auth):
  - Official best-track (truth): RAL open b-deck repository (NHC/CPHC/JTWC by basin).
  - UW-CIMSS (tropic.ssec.wisc.edu): ADT/SATCON/DPRINT/DMINT history text + shear snapshot.
  - GFS 0.25 deg analyses: NOMADS grib-filter (filter_gfs_0p25.pl), decoded with cfgrib.

Reuses the FrostByte theme from forecast_meteogram.py and mirrors the b-deck / GFS /
annulus-mean patterns from tropical_wpac.py and fbyt.py. Interpreter: ./.venv-1/bin/python3.

Author: Evan J. Lane / FrostByte
"""

import os

# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
import fb_paths
import fb_banner        # broadcast banner (shared house header)
# --- end FrostByte paths ---
import re
import sys
import math
import json
import time
import logging
import argparse
from datetime import datetime, timedelta, timezone

import numpy as np

import matplotlib
matplotlib.use("Agg")

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from matplotlib.collections import LineCollection
import matplotlib.patheffects as pe

import requests

UTC = timezone.utc
SSEC = "https://tropic.ssec.wisc.edu/real-time"
RAL = "hurricanes.ral.ucar.edu/repository/data/bdecks_open"
NOMADS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
UA = {"User-Agent": "Mozilla/5.0 FrostByte/1.0"}
# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)
CACHE_DIR = fb_paths.CACHE_DIR

# =============================================================================
#  FrostByte theme -- reuse forecast_meteogram's helpers; fall back to a local
#  minimal version so the module still runs if that import ever breaks.
# =============================================================================
FIG_BG_COLOR = "#333333"
AXES_BG_COLOR = "#2B2B2B"
GLASS_ACCENT = "#00BFFF"
GLASS_FILL = "#222A35"
GRID_COLOR = "#555555"
BYLINE_GRAY = "#9AA0A6"
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()]

plt.rcParams["font.family"] = "DejaVu Sans"
plt.rcParams.update({
    "text.color": "white", "axes.labelcolor": "white",
    "xtick.color": "white", "ytick.color": "white",
    "axes.edgecolor": GLASS_ACCENT, "axes.linewidth": 2.0,
    "figure.facecolor": FIG_BG_COLOR, "axes.facecolor": AXES_BG_COLOR,
    "legend.facecolor": AXES_BG_COLOR, "legend.edgecolor": GLASS_ACCENT,
    "legend.fancybox": True,
})

try:
    from forecast_meteogram import draw_title_plate, resolve_badge_icon, style_legend
    _HAVE_THEME = True
except Exception:                                        # pragma: no cover
    _HAVE_THEME = False
    draw_title_plate = resolve_badge_icon = None

    def style_legend(legend):
        if legend is None:
            return
        legend.get_frame().set_facecolor(GLASS_FILL)
        legend.get_frame().set_edgecolor(GLASS_ACCENT)
        for t in legend.get_texts():
            t.set_color("white")


def frost_header(fig, title, x0=0.07, x1=0.93, band_bottom=0.940,
                 plate_h=0.050, badge_ratio=1.22):
    """FrostByte title header tuned for these tc_diagnostics charts: a roomy
    blue-glass title plate (the cyan rim has real padding around the text) with
    the emblem sized PROPORTIONAL to the plate height (badge_ratio × plate_h,
    kept square in inches and vertically centered on the plate), and the byline
    tucked just UNDER the title bar. Falls back to plain text if theme helpers
    or the emblem are unavailable."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # The legacy plate/emblem geometry args no longer apply — the
        # banner spans the image and sizes itself off the figure.
        fb_banner.draw_top_banner(fig, title)
        return

    fig_w, fig_h = fig.get_size_inches()
    badge_h = plate_h * badge_ratio
    badge_w = badge_h * fig_h / fig_w                    # square in inches
    badge_y = band_bottom + (plate_h - badge_h) / 2.0    # center emblem on plate

    icon_left = x1
    icon = resolve_badge_icon() if resolve_badge_icon else None
    if icon is not None:
        icon_left = x1 - badge_w
        iax = fig.add_axes([icon_left, badge_y, badge_w, badge_h], zorder=13)
        iax.imshow(icon, interpolation="antialiased")
        iax.axis("off"); iax.patch.set_alpha(0.0)

    n = len(title)
    ts = 17 if n <= 72 else (15 if n <= 96 else 13)
    if draw_title_plate is not None:
        try:
            draw_title_plate(fig, x0, band_bottom, plate_h, title, None,
                             main_fontsize=ts, max_w=icon_left - x0 - 0.015)
        except Exception:
            fig.text(x0, band_bottom + plate_h / 2, title, color="white",
                     weight="bold", fontsize=ts, va="center", path_effects=TEXT_OUTLINE)
    else:
        fig.text(x0, band_bottom + plate_h / 2, title, color="white",
                 weight="bold", fontsize=ts, va="center", path_effects=TEXT_OUTLINE)

    # Byline just UNDER the title bar (left-aligned under the plate).
    fig.text(x0 + 0.004, band_bottom - 0.014, "created by: Evan J. Lane",
             color=BYLINE_GRAY, fontsize=8, ha="left", va="top", zorder=13)


def _finalize_plot(label_axes, line_axes, legends):
    """Common polish for every tc_diagnostics chart (matches tropical_wpac's look):
    black outline on tick + axis-label text, a black stroke behind every plotted
    line / colored segment (so they read on the dark theme), and legends lifted
    ABOVE all the data lines."""
    for a in label_axes:
        for lab in a.get_xticklabels() + a.get_yticklabels():
            lab.set_path_effects(TEXT_OUTLINE)
        a.xaxis.label.set_path_effects(TEXT_OUTLINE)
        a.yaxis.label.set_path_effects(TEXT_OUTLINE)
    for a in line_axes:
        for ln in a.get_lines():
            lw = ln.get_linewidth()
            if lw and lw > 0:
                ln.set_path_effects([pe.withStroke(linewidth=lw + 2.0, foreground="black"),
                                     pe.Normal()])
        for coll in a.collections:
            if isinstance(coll, LineCollection):
                lws = coll.get_linewidths()
                base = float(lws[0]) if len(lws) else 3.2
                coll.set_path_effects([pe.withStroke(linewidth=base + 2.0, foreground="black"),
                                       pe.Normal()])
    for leg in legends:
        if leg is not None:
            leg.set_zorder(1000)


def _legend_under_axis(fig, ax, handles, ncol, style=None, gap_in=0.08, foot_in=0.18,
                       **kw):
    """A full-width legend strip under the date axis, where it cannot cover data.

    Hung a fixed distance in INCHES below the axes' bottom edge rather than at
    an axes or figure fraction, so it rides along when the header grows the
    figure (broadcast) or grows the plot up into the reclaimed band (minimal)
    -- neither of those moves a legend. Its FRAME sits `gap_in` under the tick
    labels and axis title, and the axes' bottom is raised until the frame
    clears the foot of the figure by `foot_in`; the top of the plot stays put.
    `style` is applied before measuring: a styled rim is wider than the box.
    No handles, no strip (returns None)."""
    from matplotlib.transforms import ScaledTranslation
    if not handles:
        return None
    fig.canvas.draw()
    r = fig.canvas.get_renderer()
    base = ax.get_window_extent(r).y0
    furniture_in = (base - ax.get_tightbbox(r).y0) / fig.dpi
    leg = fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0, 0, 1, 0),
                     bbox_transform=ax.transAxes, mode="expand", borderaxespad=0.0,
                     ncol=ncol, **kw)
    if style:
        style(leg)
    fig.canvas.draw()
    # Hung at the axes' bottom, full axes width, for now: the rim pokes out
    # past both. Pull it back in so the frame lines up with the plot's own.
    frame = leg.get_frame().get_window_extent(r)
    box = ax.get_window_extent(r)
    rim_x = (box.x0 - frame.x0) / box.width
    drop_in = furniture_in + gap_in + (frame.y1 - base) / fig.dpi
    leg.set_bbox_to_anchor((rim_x, 0, 1 - 2 * rim_x, 0), transform=ax.transAxes
                           + ScaledTranslation(0, -drop_in, fig.dpi_scale_trans))
    pos = ax.get_position()
    y0 = (foot_in + frame.height / fig.dpi + furniture_in + gap_in) / fig.get_figheight()
    ax.set_position([pos.x0, y0, pos.width, pos.y1 - y0])
    return leg


def _zulu_date_axis(ax, maxticks=12):
    """UTC date x-axis labeled with the Zulu hour (e.g. 'Jul-20 12Z'), shared by
    the consensus / shear / Dvorak charts so their axes match. A bare '%b-%d'
    printed the same day twice under the auto-locator's 12-hourly ticks
    (Jul-20, Jul-20, ...); adding the hour makes every tick unique and keeps the
    axis explicitly in UTC. Tick density stays adaptive (AutoDateLocator) so it
    reads well for both the few-day real-time ADT list and multi-week best
    tracks, always anchored on synoptic hours."""
    ax.xaxis_date()
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=maxticks))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b-%d %HZ"))
    for lb in ax.get_xticklabels():
        lb.set_rotation(30); lb.set_ha("right"); lb.set_rotation_mode("anchor")


def _dbg(msg):
    """Visible [tcdiag] progress line on stderr (terminal + GUI job log)."""
    print(f"[tcdiag] {msg}", file=sys.stderr, flush=True)


# =============================================================================
#  Storm-id resolution
# =============================================================================
_BASIN_LETTER_TO_ATCF = {"W": "WP", "L": "AL", "E": "EP", "C": "CP",
                         "A": "IO", "B": "IO", "S": "SH", "P": "SH"}
# UW-CIMSS shear-snapshot basin path segment by ATCF basin.
_ATCF_TO_SHEARPATH = {"WP": "westpac", "AL": "atlantic", "EP": "eastpac",
                      "CP": "cpac", "IO": "nindian", "SH": "shem"}


def resolve_ids(query, default_year=None):
    """Map a storm query to the ids the various feeds want. Returns a dict:
    {atcf: 'WP092026', short: '09W', basin: 'WP', num: '09', year: '2026',
     shearpath: 'westpac'}  -- or None if it doesn't look like a storm designation.

    Accepts 'WP092026' / 'wp092026' (ATCF), '09W' / '97W' (JTWC), 'AL05' etc."""
    q = str(query or "").strip().upper()
    year = default_year or str(datetime.now(UTC).year)
    m = re.match(r"^([A-Z]{2})(\d{2})(\d{4})$", q)                 # WP092026
    if m:
        basin, num, year = m.group(1), m.group(2), m.group(3)
    else:
        m = re.match(r"^(\d{2})([A-Z])$", q)                      # 09W / 97W
        if m and m.group(2) in _BASIN_LETTER_TO_ATCF:
            basin, num = _BASIN_LETTER_TO_ATCF[m.group(2)], m.group(1)
        else:
            m = re.match(r"^([A-Z]{2})(\d{2})$", q)               # WP09
            if m and m.group(1) in _ATCF_TO_SHEARPATH:
                basin, num = m.group(1), m.group(2)
            else:
                return None
    letter = {v: k for k, v in _BASIN_LETTER_TO_ATCF.items()}.get(basin, "W")
    return {"atcf": f"{basin}{num}{year}", "short": f"{num}{letter}",
            "basin": basin, "num": num, "year": year,
            "shearpath": _ATCF_TO_SHEARPATH.get(basin, "westpac")}


# =============================================================================
#  JTWC best-track (RAL b-deck)  -- compact reimpl of tropical_wpac._fetch_ral_bdeck
# =============================================================================
def _fetch_tcw_bdeck(atcf_id, timeout=15):
    """Fallback observed track from JTWC's PUBLIC product feed when RAL has no b-deck yet
    (fresh WP/IO/SH invests). Fetches metoc /jtwc/products/<stem>.tcw (JMV 3.0) and parses
    its fix history: lines like '9726071300 108N1368E  25' = <num><yr2><mmddhh>,
    <lat*10><N/S>, <lon*10><E/W>, <vmax kt>. Returns the same dict shape as fetch_bdeck
    (mslp all-NaN -- .tcw carries no pressure), or None. Verified live 2026-07-13."""
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r"([A-Za-z]{2})(\d{2})(\d{4})", atcf_id or "")
    if not m:
        return None
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)
    prefix = f"{num}{year[2:]}"                       # fix lines start with '9726'
    url = f"https://www.metoc.navy.mil/jtwc/products/{basin}{num}{year[2:]}.tcw"
    try:
        r = requests.get(url, headers=UA, verify=False, timeout=timeout)
    except Exception:
        return None
    if (r.status_code != 200 or "AccessDenied" in r.text[:300]
            or "<Error" in r.text[:300] or len(r.text) < 40):
        return None
    line_re = re.compile(r"^(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})\s+(\d{2,4})([NS])(\d{3,5})([EW])\s+(-?\d+)")
    rows = {}
    for ln in r.text.splitlines():
        mm = line_re.match(ln.strip())
        if not mm or (mm.group(1) + mm.group(2)) != prefix:
            continue
        try:
            dt = datetime(2000 + int(mm.group(2)), int(mm.group(3)), int(mm.group(4)),
                          int(mm.group(5)), tzinfo=UTC)
        except Exception:
            continue
        la = int(mm.group(6)) / 10.0 * (-1 if mm.group(7) == "S" else 1)
        lo = int(mm.group(8)) / 10.0 * (-1 if mm.group(9) == "W" else 1)
        try:
            vv = float(mm.group(10))
        except Exception:
            vv = np.nan
        if -90 <= la <= 90 and -180 <= lo <= 360:
            rows[dt] = (la, lo, vv)
    if not rows:
        return None
    times = sorted(rows)
    return {"time": times,
            "lat": np.array([rows[t][0] for t in times]),
            "lon": np.array([rows[t][1] for t in times]),
            "vmax": np.array([rows[t][2] for t in times]),
            "mslp": np.full(len(times), np.nan),
            "name": None}


# --- best-track history cache ------------------------------------------------
# RAL's open b-deck mirror routinely truncates WP/IO invests to a lone TCVitals
# line (and JTWC's .tcw feed can be short too), so every full fetch is persisted
# to data/tcdiag_bdeck_<id>.json and merged forward. That makes the fix HISTORY
# survive a truncated/rotated source -- the intensity line, motion arrows, and the
# GFS-shear cache lookups all key off it.
_THIN_BDECK = 3   # RAL served <=this many fixes -> also try the .tcw history feed

# Invest numbers (90-99) are handed out again and again through a season, so one
# id names several systems: EP902026 was a disturbance near 140W on Aug 18-20 and
# another off Mexico from Sep 25. Unioned, the two made one "track" -- the trend
# chart spanned five weeks with the intensity line ruled straight across the
# gap. One system's fixes sit 6 h apart (a lone-line source polled by an app
# closed overnight leaves 12-18 h), and a number only comes back after the
# other nine have been used, so a gap longer than this starts a new system and
# only the newest is kept. Numbered storms are never reissued.
_NEW_SYSTEM_GAP_H = 48


def _is_invest(atcf_id):
    """True for a 90-99 number, the ones handed out again through a season."""
    m = re.match(r"[A-Za-z]{2}(\d{2})\d{4}$", atcf_id or "")
    return bool(m) and int(m.group(1)) >= 90


def _newest_system(atcf_id, rows):
    """{time: fix} of the newest system that has held this invest number: the
    fixes after the last gap over _NEW_SYSTEM_GAP_H. Numbered storms pass
    through untouched."""
    if not _is_invest(atcf_id):
        return rows
    times = sorted(rows)
    start = 0
    for i in range(1, len(times)):
        if (times[i] - times[i - 1]).total_seconds() > _NEW_SYSTEM_GAP_H * 3600:
            start = i
    return {t: rows[t] for t in times[start:]}


def _rows_to_bd(rows, name):
    times = sorted(rows)
    return {"time": times,
            "lat": np.array([rows[t][0] for t in times]),
            "lon": np.array([rows[t][1] for t in times]),
            "vmax": np.array([rows[t][2] for t in times]),
            "mslp": np.array([rows[t][3] for t in times]),
            "name": name}


def _bd_to_rows(bd):
    return {t: (bd["lat"][i], bd["lon"][i], bd["vmax"][i], bd["mslp"][i])
            for i, t in enumerate(bd["time"])}


def _parse_ral_bdeck(txt):
    """Parse RAL/ATCF BEST lines into a b-deck dict, or None if none present."""
    def _coord(s):
        s = str(s).strip()
        try:
            v = float(s[:-1]) / 10.0
            return -v if s[-1] in ("S", "W") else v
        except Exception:
            return np.nan
    rows, name = {}, None
    for ln in txt.splitlines():
        p = [c.strip() for c in ln.split(",")]
        if len(p) < 10 or p[4].upper() != "BEST":
            continue
        try:
            dt = datetime.strptime(p[2], "%Y%m%d%H").replace(tzinfo=UTC)
        except Exception:
            continue
        la, lo = _coord(p[6]), _coord(p[7])
        try:
            vv = float(p[8])
        except Exception:
            vv = np.nan
        try:
            pp = float(p[9])
        except Exception:
            pp = np.nan
        if dt not in rows and np.isfinite(la) and np.isfinite(lo):
            rows[dt] = (la, lo, vv, pp)
        if len(p) > 27 and p[27] and not p[27].isdigit() and p[27].upper() != "INVEST":
            name = p[27]
    return _rows_to_bd(rows, name) if rows else None


def _bdeck_cache_path(atcf_id):
    return os.path.join(CACHE_DIR, f"tcdiag_bdeck_{atcf_id}.json")


def _load_bdeck_cache(atcf_id):
    """Persisted best-track history -> ({time: (lat, lon, vmax, mslp)}, name)."""
    try:
        with open(_bdeck_cache_path(atcf_id)) as fh:
            d = json.load(fh)
    except Exception:
        return {}, None
    num = lambda v: float(v) if v is not None else np.nan
    rows = {}
    for r in d.get("rows", []):
        try:
            t = datetime.strptime(r["t"], "%Y%m%d%H").replace(tzinfo=UTC)
        except Exception:
            continue
        rows[t] = (num(r.get("lat")), num(r.get("lon")),
                   num(r.get("vmax")), num(r.get("mslp")))
    return rows, d.get("name")


def _save_bdeck_cache(atcf_id, rows, name):
    g = lambda v: (float(v) if np.isfinite(v) else None)
    out = {"name": name,
           "rows": [{"t": t.strftime("%Y%m%d%H"), "lat": g(v[0]), "lon": g(v[1]),
                     "vmax": g(v[2]), "mslp": g(v[3])} for t, v in sorted(rows.items())]}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_bdeck_cache_path(atcf_id), "w") as fh:
            json.dump(out, fh)
    except Exception:
        pass


def _union_rows(base, new):
    """Merge two {time: (lat,lon,vmax,mslp)} maps. `new` wins per fix, but a
    non-finite field in `new` falls back to `base` (keeps RAL's mslp under a
    .tcw fix, or history under a fresh fix)."""
    merged = dict(base)
    for t, v in new.items():
        old = base.get(t)
        merged[t] = (tuple(v[i] if np.isfinite(v[i]) else old[i] for i in range(4))
                     if old else v)
    return merged


def _merge_persist_bdeck(atcf_id, live):
    """Union a freshly fetched b-deck (or None) with the on-disk history, write the
    merged history back, and return it (None if nothing anywhere). Fresh finite
    values win per fix; older fields are kept where the fresh source lacks them."""
    hist_rows, hist_name = _load_bdeck_cache(atcf_id)
    live_rows = _bd_to_rows(live) if live else {}
    union = _union_rows(hist_rows, live_rows)
    merged = _newest_system(atcf_id, union)
    if not merged:
        _dbg(f"no b-deck for {atcf_id}")
        return None
    if len(merged) < len(union):
        _dbg(f"b-deck: dropped {len(union) - len(merged)} fix(es) before "
             f"{min(merged):%Y-%m-%d %HZ} -- an earlier system that held {atcf_id}")
    # A name speaks for this system only if some of the fixes it came with
    # survived the cut (a lagging mirror can still serve the previous holder).
    live_name = (live or {}).get("name") if any(t in live_rows for t in merged) else None
    if not any(t in hist_rows for t in merged):
        hist_name = None
    name = live_name or hist_name
    _save_bdeck_cache(atcf_id, merged, name)
    from_hist = sum(1 for t in merged if t not in live_rows)
    if from_hist:
        _dbg(f"b-deck: {len(merged) - from_hist} live fix(es) + {from_hist} "
             f"from history = {len(merged)} total")
    return _rows_to_bd(merged, name)


def fetch_bdeck(atcf_id, timeout=15, now=None):
    """Observed JTWC BEST track. Prefers RAL's open b-deck, falls back to JTWC's
    public .tcw feed when RAL is missing/thin, then merges with the persisted
    history cache so a truncated source still yields the full track. Returns
    dict(time[list datetime], lat, lon, vmax, mslp, name) sorted by time, or None.
    No staleness gate (we want full history even for a just-ended storm)."""
    now = now or datetime.now(UTC)
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    m = re.match(r"([A-Za-z]{2})(\d{2})(\d{4})", atcf_id or "")
    if not m:
        return None
    basin, num, year = m.group(1).lower(), m.group(2), m.group(3)
    ydirs = [year] if basin != "sh" else [year, str(int(year) - 1)]
    urls = []
    for yd in ydirs:
        urls.append(f"http://{RAL}/{yd}/b{basin}{num}{year}.dat")
        urls.append(f"https://{RAL}/{yd}/b{basin}{num}{year}.dat")
    urls.append(f"http://{RAL}/b{basin}{num}{year}.dat")
    txt = None
    for u in urls:
        try:
            r = requests.get(u, headers=UA, verify=False, timeout=timeout)
            if r.status_code == 200 and r.text.count(",") > 10 and "<html" not in r.text[:200].lower():
                txt = r.text
                _dbg(f"b-deck fetched: {u}")
                break
        except Exception:
            continue
    ral = _parse_ral_bdeck(txt) if txt else None

    # RAL missing, header-only, or truncated to a lone TCVitals line (its bdecks_open
    # mirror routinely collapses WP/IO invests -- e.g. 97W): the JTWC PUBLIC product
    # feed (/jtwc/products/<stem>.tcw) carries the working best-track fix HISTORY.
    # Fetch it when RAL is thin and UNION the two -- .tcw supplies the history, RAL's
    # lone line supplies the newest TCVitals fix. Mirrors
    # tropical_wpac._fetch_jtwc_products_bdeck.
    # Thin is judged on the newest holder of the number: RAL's WP files keep
    # every earlier holder above it (bwp912026.dat carries four 91Ws).
    # So is an invest whose newest holder ENDED days ago: RAL can lag a
    # reissued number by a day or more, and until it catches up its file is
    # all the previous holder (bwp932026.dat on 2026-09-28 was August's 93W,
    # last fix Aug 16, while the live 93W sat at 15N 156E). Asking .tcw costs
    # one request, and it has nothing for a finished storm, so a just-ended
    # storm keeps its full history.
    live_rows = _bd_to_rows(ral) if ral else {}
    newest = _newest_system(atcf_id, live_rows)
    stale = (_is_invest(atcf_id) and newest
             and now - max(newest) > timedelta(hours=_NEW_SYSTEM_GAP_H))
    if len(newest) < _THIN_BDECK or stale:
        tcw = _fetch_tcw_bdeck(atcf_id, timeout=timeout)
        if tcw is not None:
            _dbg(f"b-deck via JTWC .tcw: {len(tcw['time'])} fixes for {atcf_id}"
                 + ("" if ral is None else f" (RAL served {len(ral['time'])})"))
            # RAL's newest fix wins where present; .tcw history fills the rest.
            live_rows = _union_rows(_bd_to_rows(tcw), live_rows)
    live = _rows_to_bd(live_rows, (ral or {}).get("name")) if live_rows else None

    # Merge with the persisted history so a truncated/rotated source still yields the
    # full curve; the union is written back for next time.
    return _merge_persist_bdeck(atcf_id, live)


def motion_series(times, lats, lons):
    """Per-fix storm motion (bearing_deg toward, speed_kt) from consecutive fixes,
    using real dt. First point copies the second. Returns (dirs, speeds)."""
    dirs, spds = [], []
    for i in range(len(times)):
        a, b = (i - 1, i) if i > 0 else (0, 1 if len(times) > 1 else 0)
        if a == b:
            dirs.append(0.0); spds.append(0.0); continue
        dt_h = max((times[b] - times[a]).total_seconds() / 3600.0, 1e-6)
        lat1, lon1, lat2, lon2 = lats[a], lons[a], lats[b], lons[b]
        if not all(np.isfinite([lat1, lon1, lat2, lon2])):
            dirs.append(0.0); spds.append(0.0); continue
        dLon = math.radians(lon2 - lon1)
        y = math.sin(dLon) * math.cos(math.radians(lat2))
        x = (math.cos(math.radians(lat1)) * math.sin(math.radians(lat2))
             - math.sin(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.cos(dLon))
        brg = (math.degrees(math.atan2(y, x)) + 360) % 360
        R = 6371.0
        dlat = math.radians(lat2 - lat1)
        aa = (math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1))
              * math.cos(math.radians(lat2)) * math.sin(dLon / 2) ** 2)
        dist_nm = (R * 2 * math.atan2(math.sqrt(aa), math.sqrt(1 - aa))) / 1.852
        dirs.append(brg); spds.append(dist_nm / dt_h)
    return np.array(dirs), np.array(spds)


# =============================================================================
#  UW-CIMSS intensity history + shear snapshot
# =============================================================================
def _get(url, timeout=25):
    r = requests.get(url, headers=UA, timeout=timeout)
    r.raise_for_status()
    return r.text


def _parse_cimss_dt(datestr, timestr):
    """'2026JUL01' + '1800'|'022000'|'140000' -> aware datetime (UTC)."""
    t = str(timestr).strip()
    fmt = "%H%M%S" if len(t) >= 6 else "%H%M"
    return datetime.strptime(str(datestr).strip() + t.zfill(4 if fmt == "%H%M" else 6),
                             "%Y%b%d" + fmt).replace(tzinfo=UTC)


def fetch_intensity_estimates(ids):
    """Fetch + parse the four CIMSS intensity histories. Returns dict name -> list of
    dicts {t, vmax, mslp, v25, v75, sensor}. Missing/failed feeds are simply absent."""
    short, yr = ids["short"], ids["year"]
    out = {}

    def _num(x):
        try:
            v = float(x)
            return v if np.isfinite(v) else None
        except Exception:
            return None

    # ADT: header block then columns  Date  Time(HHMMSS)  CI  MSLP  Vmax ...
    try:
        recs = []
        for ln in _get(f"{SSEC}/adt/{short}-list.txt").splitlines():
            p = ln.split()
            if len(p) < 5 or not re.match(r"^\d{4}[A-Za-z]{3}\d{2}$", p[0]):
                continue
            try:
                t = _parse_cimss_dt(p[0], p[1])
            except Exception:
                continue
            recs.append({"t": t, "mslp": _num(p[3]), "vmax": _num(p[4]),
                         "v25": None, "v75": None, "sensor": None})
        if recs:
            out["ADT"] = recs
            _dbg(f"ADT: {len(recs)} estimates")
    except Exception as e:
        _dbg(f"ADT unavailable: {e}")

    # SATCON: YEAR BS NM ORDDATE SATCDATE SATCTIME ALAT ALON MEM MLP MSW
    try:
        recs = []
        for ln in _get(f"{SSEC}/satcon/archive/{yr}/satconhist_{yr}{short}.txt").splitlines():
            p = ln.split()
            if len(p) < 11 or not re.match(r"^\d{4}[A-Za-z]{3}\d{2}$", p[4]):
                continue
            try:
                t = _parse_cimss_dt(p[4], p[5])
            except Exception:
                continue
            recs.append({"t": t, "mslp": _num(p[9]), "vmax": _num(p[10]),
                         "v25": None, "v75": None, "sensor": None})
        if recs:
            out["SATCON"] = recs
            _dbg(f"SATCON: {len(recs)} estimates")
    except Exception as e:
        _dbg(f"SATCON unavailable: {e}")

    # DPRINT / DMINT: header line names the columns; parse by header.
    for key, url in (("DPRINT", f"{SSEC}/DPRINT/{yr}/DPRINThist_{yr}_{short}.txt"),
                     ("DMINT", f"{SSEC}/DMINT/{yr}/DMINThist_{yr}_{short}.txt")):
        try:
            recs = _parse_headered(_get(url), _num)
            if recs:
                out[key] = recs
                _dbg(f"{key}: {len(recs)} estimates")
        except Exception as e:
            _dbg(f"{key} unavailable: {e}")
    return out


def _parse_headered(text, _num):
    """Parse the DPRINT/DMINT whitespace tables using their header row to locate the
    Date/Time/VMAX/percentile/sensor columns (DMINT has an extra MW_Sensor column)."""
    lines = [l for l in text.splitlines() if l.strip()]
    hdr = next((l for l in lines if "VMAX" in l and "Date" in l), None)
    if not hdr:
        return []
    cols = hdr.split()
    idx = {c: i for i, c in enumerate(cols)}
    ci_v = idx.get("VMAX"); ci_25 = idx.get("VMAX_25percentile")
    ci_75 = idx.get("VMAX_75percentile"); ci_sensor = idx.get("MW_Sensor")
    ci_mslp = idx.get("MSLP")
    recs = []
    for ln in lines:
        p = ln.split()
        if not p or not re.match(r"^\d{4}[A-Za-z]{3}\d{2}$", p[0]) or len(p) <= (ci_v or 0):
            continue
        try:
            t = _parse_cimss_dt(p[0], p[1])
        except Exception:
            continue
        recs.append({"t": t, "vmax": _num(p[ci_v]) if ci_v is not None else None,
                     "mslp": _num(p[ci_mslp]) if ci_mslp is not None else None,
                     "v25": _num(p[ci_25]) if ci_25 is not None else None,
                     "v75": _num(p[ci_75]) if ci_75 is not None else None,
                     "sensor": p[ci_sensor] if ci_sensor is not None and len(p) > ci_sensor else None})
    return recs


def fetch_shear_snapshot(ids):
    """Current CIMSS deep-layer shear (kt, deg) from shear.<short>.txt, or None."""
    try:
        txt = _get(f"{SSEC}/{ids['shearpath']}/storm/shear/shear.{ids['short']}.txt")
    except Exception as e:
        _dbg(f"shear snapshot unavailable: {e}")
        return None
    mag = re.search(r"Shear Magnitude\s*:\s*[\d.]+\s*m/s\s*\(([\d.]+)\s*kts\)", txt)
    dr = re.search(r"Direction\s*:\s*([\d.]+)\s*deg", txt)
    if not mag:
        return None
    return {"vmag_kt": float(mag.group(1)),
            "dir_deg": float(dr.group(1)) if dr else None}


# =============================================================================
#  Intensity-consensus plot
# =============================================================================
# Distinct FrostByte-palette colors per estimator.
_EST_STYLE = {
    "ADT":    dict(color="#00BFFF", marker="o", label="ADT (IR Dvorak)"),
    "SATCON": dict(color="#FFD700", marker="s", label="SATCON (consensus)"),
    "DPRINT": dict(color="#FFA500", marker="^", label="D-PRINT (deep IR)"),
    "DMINT":  dict(color="#7CFC00", marker="D", label="D-MINT (microwave)"),
}


def plot_consensus(ids, out_path, metric="vmax"):
    is_mslp = (metric == "mslp")
    _dbg(f"consensus[{metric}]: {ids['atcf']} ({ids['short']})")
    bd = fetch_bdeck(ids["atcf"])
    est = fetch_intensity_estimates(ids)
    if not bd and not est:
        print(f"SCRIPT FAILED: no best-track or CIMSS intensity data for {ids['atcf']}.")
        return False
    name = (bd or {}).get("name") or ids["short"]

    fig = plt.figure(figsize=(13, 8.5))
    fig.set_facecolor(FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.12, 0.88, 0.78])
    ax.set_facecolor(AXES_BG_COLOR)

    # DPRINT / DMINT 25/75% envelopes (wind only -- there's no pressure percentile).
    for key in ("DPRINT", "DMINT") if not is_mslp else ():
        recs = est.get(key)
        if not recs:
            continue
        env = [r for r in recs if r["v25"] and r["v75"] and r["v25"] > 0]
        tt = [r["t"] for r in env]
        lo = [r["v25"] for r in env]
        hi = [r["v75"] for r in env]
        if tt:
            ax.fill_between(tt, lo, hi, color=_EST_STYLE[key]["color"], alpha=0.13, zorder=1)

    # Estimator series.
    for key, style in _EST_STYLE.items():
        recs = est.get(key)
        if not recs:
            continue
        tt = [r["t"] for r in recs if r.get(metric) and r[metric] > 0]  # 0 = land/no-analysis
        vv = [r[metric] for r in recs if r.get(metric) and r[metric] > 0]
        if not tt:
            continue                                 # e.g. DPRINT/DMINT carry no pressure
        lw = 0 if key == "DMINT" else 1.8            # DMINT is per-pass -> markers only
        ax.plot(tt, vv, color=style["color"], lw=lw, marker=style["marker"],
                ms=5, mec="black", mew=0.4, label=style["label"], zorder=4,
                linestyle="none" if lw == 0 else "-")

    # Best-track (truth) -- thick reference line on top. Label the ISSUING AGENCY by
    # basin (this module serves every basin, not just the WPac it grew up in): NHC for
    # the Atlantic + E-Pac, CPHC for the Central Pacific, JTWC for the West Pacific and
    # the Southern/Indian-Ocean basins. Matches the byline agency the tropical_* cone
    # products already pick per storm_id.
    _bt_agency = {"AL": "NHC", "EP": "NHC", "CP": "CPHC"}.get(
        str(ids.get("basin", "")).upper(), "JTWC")
    if bd:
        good = np.isfinite(bd[metric]) & (bd[metric] > 0)
        ax.plot(np.array(bd["time"])[good], bd[metric][good], color="white", lw=3.2,
                marker="o", ms=4, label=f"{_bt_agency} best-track", zorder=6,
                path_effects=[pe.withStroke(linewidth=5, foreground="black")])

    ax.set_ylabel("Minimum Central Pressure (hPa)" if is_mslp
                  else "Maximum Sustained Wind (kt)", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.set_xlabel("Date (UTC)", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)
    _zulu_date_axis(ax)
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT); sp.set_linewidth(2.0)
    # One row under the date axis, clear of the estimates (inside the frame it
    # sat on whatever the storm did first).
    handles, _ = ax.get_legend_handles_labels()
    leg = _legend_under_axis(fig, ax, handles, ncol=max(1, len(handles)),
                             style=style_legend, framealpha=0.9)
    _finalize_plot([ax], [ax], [leg])

    kind = "MSLP Consensus" if is_mslp else "Intensity Consensus"
    title = f"Satellite {kind}  —  {name} ({ids['short']}, {ids['year']})"
    try:
        frost_header(fig, title, x0=0.07, x1=ax.get_position().x1)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)

    # FrostByte watermark, bottom-left inside the chart panel.
    if draw_map_watermark:
        draw_map_watermark(ax)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    fig.savefig(out_path, dpi=200, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Success: {kind.lower()} {name} ({ids['atcf']}) -> {out_path}")
    return True


# =============================================================================
#  GFS shear computation  (NOMADS grib-filter + annulus mean, à la fbyt.py)
# =============================================================================
_SHLEVS = (200, 500, 850)


def _gfs_uv_box(clat, clon, cyc, half_deg=8.0, timeout=45):
    """One GFS analysis (f000) subset: u,v at 200/500/850 hPa over a box around the
    storm center at cycle `cyc`. Returns {lat(asc), lon, u{lev}, v{lev}} or None."""
    lev_q = "".join(f"&lev_{l}_mb=on" for l in _SHLEVS)
    var_q = "&var_UGRD=on&var_VGRD=on"
    lo0 = max(0.0, (clon % 360.0) - half_deg); lo1 = min(359.75, (clon % 360.0) + half_deg)
    la0, la1 = max(-85.0, clat - half_deg), min(85.0, clat + half_deg)
    box = (f"&subregion=&leftlon={lo0:.2f}&rightlon={lo1:.2f}"
           f"&toplat={la1:.2f}&bottomlat={la0:.2f}")
    q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
         f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f000{var_q}{lev_q}{box}")
    try:
        r = requests.get(NOMADS_FILTER + q, headers={"User-Agent": "FrostByte-FBYT/1.0"},
                         timeout=timeout)
    except Exception:
        return None
    if r.status_code != 200 or len(r.content) < 1500 or r.content[:1] == b"<":
        return None
    import tempfile
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
    tf.write(r.content); tf.close()
    try:
        ds = xr.open_dataset(tf.name, engine="cfgrib", backend_kwargs=dict(
            indexpath="", filter_by_keys={"typeOfLevel": "isobaricInhPa"}))
        lat = ds["latitude"].values; lon = ds["longitude"].values
        u = {l: ds["u"].sel(isobaricInhPa=l).values for l in _SHLEVS}
        v = {l: ds["v"].sel(isobaricInhPa=l).values for l in _SHLEVS}
        ds.close()
    except Exception:
        return None
    finally:
        try:
            os.unlink(tf.name)
        except Exception:
            pass
    if len(lat) > 1 and lat[0] > lat[-1]:              # GRIB lats run N->S -> flip
        lat = lat[::-1]
        u = {l: u[l][::-1] for l in u}; v = {l: v[l][::-1] for l in v}
    return {"lat": lat, "lon": lon, "u": u, "v": v}


def _ring_pts(la, lo, r0_nm=180.0, r1_nm=420.0, naz=24, nr=4):
    r = np.linspace(r0_nm, r1_nm, nr)[:, None]
    az = np.linspace(0, 2 * math.pi, naz, endpoint=False)[None, :]
    dla = (r / 60.0) * np.cos(az)
    dlo = (r / 60.0) * np.sin(az) / max(0.2, math.cos(math.radians(la)))
    return (la + dla).ravel(), (lo + dlo).ravel()


def _annulus_mean(fld2d, lat_g, lon_g, la, lo):
    """Mean of a 2-D field over the 3-7° steering annulus around (la, lo)."""
    las, los = _ring_pts(la, lo % 360.0)
    i = np.clip(np.searchsorted(lat_g, las) - 1, 0, len(lat_g) - 2)
    j = np.clip(np.searchsorted(lon_g, los % 360.0) - 1, 0, len(lon_g) - 2)
    fy = np.clip((las - lat_g[i]) / np.maximum(lat_g[i + 1] - lat_g[i], 1e-9), 0, 1)
    fx = np.clip((los % 360.0 - lon_g[j]) / np.maximum(lon_g[j + 1] - lon_g[j], 1e-9), 0, 1)
    q = (fld2d[i, j] * (1 - fy) * (1 - fx) + fld2d[i + 1, j] * fy * (1 - fx)
         + fld2d[i, j + 1] * (1 - fy) * fx + fld2d[i + 1, j + 1] * fy * fx)
    return float(np.nanmean(q))


def _shear_at(box, la, lo):
    """(deep_mag_kt, deep_dir, mid_mag_kt, mid_dir) at (la, lo) from a uv box.
    Direction = compass heading the shear vector points TOWARD."""
    um = {l: _annulus_mean(box["u"][l], box["lat"], box["lon"], la, lo) for l in _SHLEVS}
    vm = {l: _annulus_mean(box["v"][l], box["lat"], box["lon"], la, lo) for l in _SHLEVS}

    def _vec(hi, lo_):
        du, dv = um[hi] - um[lo_], vm[hi] - vm[lo_]
        return math.hypot(du, dv) * 1.94384, (math.degrees(math.atan2(du, dv)) + 360) % 360
    dm, dd = _vec(200, 850)
    mm, md = _vec(500, 850)
    return dm, dd, mm, md


# NOMADS keeps about ten days of GFS cycles; a fix older than that has no
# field left to read shear from.
_NOMADS_DAYS = 10


def _outside_nomads(t, now):
    """Is fix time `t`'s synoptic cycle older than NOMADS still holds?"""
    cyc = t.replace(minute=0, second=0, microsecond=0)
    cyc = cyc.replace(hour=(cyc.hour // 6) * 6)
    return cyc < now - timedelta(days=_NOMADS_DAYS)


def compute_shear_series(bd, ids):
    """Deep + mid shear at each b-deck fix. Caches per cycle in data/tcdiag_shear_<id>.json,
    so reruns only fetch new cycles. Fixes older than NOMADS' ~10-day window are left NaN."""
    cpath = os.path.join(CACHE_DIR, f"tcdiag_shear_{ids['atcf']}.json")
    cache = {}
    try:
        with open(cpath) as fh:
            cache = json.load(fh)
    except Exception:
        pass
    now = datetime.now(UTC)
    N = len(bd["time"])
    dmag = np.full(N, np.nan); ddir = np.full(N, np.nan)
    mmag = np.full(N, np.nan); mdir = np.full(N, np.nan)
    fetched = skipped = 0
    for i, t in enumerate(bd["time"]):
        cyc = t.replace(minute=0, second=0, microsecond=0)
        cyc = cyc.replace(hour=(cyc.hour // 6) * 6)     # snap to synoptic cycle
        key = cyc.strftime("%Y%m%d%H")
        if key in cache:
            c = cache[key]
            dmag[i], ddir[i], mmag[i], mdir[i] = c["dm"], c["dd"], c["mm"], c["md"]
            continue
        if _outside_nomads(t, now):
            skipped += 1
            continue
        box = _gfs_uv_box(bd["lat"][i], bd["lon"][i], cyc)
        if box is None:
            _dbg(f"GFS {key} not available (skip)")
            continue
        dm, dd, mm, md = _shear_at(box, bd["lat"][i], bd["lon"][i])
        dmag[i], ddir[i], mmag[i], mdir[i] = dm, dd, mm, md
        cache[key] = {"dm": dm, "dd": dd, "mm": mm, "md": md}
        fetched += 1
        _dbg(f"GFS {key}: deep {dm:4.1f}kt/{dd:03.0f}°  mid {mm:4.1f}kt")
        time.sleep(0.8)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(cpath, "w") as fh:
            json.dump(cache, fh)
    except Exception:
        pass
    if skipped:
        _dbg(f"{skipped} fix(es) older than the NOMADS ~10-day window — no GFS shear there")
    return dmag, ddir, mmag, mdir, fetched


# =============================================================================
#  Shear trend plot
# =============================================================================
# Favorability bins (deep-layer shear, kt): low shear = favorable.
_SHEAR_BINS = [
    (27.5, 1e9, "#FF3030", "Very Unfavorable"),
    (20.0, 27.5, "#FF9500", "Unfavorable"),
    (12.5, 20.0, "#FFD700", "Neutral"),
    (7.5, 12.5, "#7CFC00", "Favorable"),
    (-1.0, 7.5, "#1E8B1E", "Very Favorable"),
]


def _shear_color(mag):
    for lo, hi, c, _ in _SHEAR_BINS:
        if lo <= mag < hi:
            return c
    return "#FF3030"


# A run that worked and found nothing to draw: an invest whose best track
# nobody has posted yet. RAL lags a reissued number (its file is still the
# previous holder's) and JTWC has no .tcw before a TCFA, so a new West Pacific
# invest can go a day with no track anywhere. Same code and marker line as
# tc_recon.EXIT_NO_FLIGHTS: the tropical auto-build books it on its own clock
# instead of the 45-minute fail leash (fb_trop_auto.NOTHING_SAID["diag"] says
# it in these words), and a job card does not call it a failure. A NAMED storm
# with no track is still a failure: that is an outage, not a quiet basin.
EXIT_NOTHING = 10
NOTHING_SAID = "no best track posted for it yet"
NOTHING = "nothing"          # plot_* return value for the outcome above


def _nothing(said, sentence):
    print(sentence)
    print(f"NOTHING_TO_MAKE {said}", flush=True)
    return NOTHING


def plot_shear(ids, out_path, hoursfwd=0):
    _dbg(f"shear: {ids['atcf']} ({ids['short']})")
    bd = fetch_bdeck(ids["atcf"])
    invest = _is_invest(ids["atcf"])
    if not bd:
        if invest:
            return _nothing(NOTHING_SAID,
                            f"No best track has been posted for {ids['atcf']} "
                            f"yet, so there is no shear trend to draw.")
        print(f"SCRIPT FAILED: no best-track for {ids['atcf']}.")
        return False
    if invest and all(_outside_nomads(t, datetime.now(UTC))
                      for t in bd["time"]):
        # Every fix is past NOMADS' window: the file is an earlier holder of
        # the number (or a long-dead invest), not the system that is live.
        return _nothing(NOTHING_SAID,
                        f"The only best track for {ids['atcf']} ends "
                        f"{max(bd['time']):%b %d} -- an earlier system that "
                        f"held the number. None has been posted for this one "
                        f"yet, so there is no shear trend to draw.")
    dmag, ddir, mmag, mdir, nf = compute_shear_series(bd, ids)
    if not np.isfinite(dmag).any():
        print(f"SCRIPT FAILED: no GFS shear could be computed for {ids['atcf']} "
              f"({len(bd['time'])} fix(es); GFS cycles either not yet posted to NOMADS "
              f"or older than its ~10-day window).")
        return False
    snap = fetch_shear_snapshot(ids)
    mo_dir, mo_spd = motion_series(bd["time"], bd["lat"], bd["lon"])
    name = bd.get("name") or ids["short"]
    x = np.array([mdates.date2num(t) for t in bd["time"]])

    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch

    fig = plt.figure(figsize=(13, 8.5))
    fig.set_facecolor(FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.12, 0.86, 0.78])
    ax.set_facecolor(AXES_BG_COLOR)
    ax2 = ax.twinx()

    # Deep-layer shear: segments colored by favorability.
    fin = np.isfinite(dmag)
    segs, cols = [], []
    for i in range(len(x) - 1):
        if fin[i] and fin[i + 1]:
            segs.append([(x[i], dmag[i]), (x[i + 1], dmag[i + 1])])
            cols.append(_shear_color(0.5 * (dmag[i] + dmag[i + 1])))
    if segs:
        ax.add_collection(LineCollection(segs, colors=cols, linewidths=3.6, zorder=5))
    ax.plot(x[fin], dmag[fin], color="none")           # keep autoscale aware of the line

    # Mid-layer shear (matplotlib breaks the line at NaN gaps).
    ax.plot(x, np.where(np.isfinite(mmag), mmag, np.nan), color="#1E90FF", lw=2.2, zorder=4)

    ymax = float(np.nanmax([np.nanmax(dmag), np.nanmax(mmag), 15.0])) * 1.18
    ax.set_ylim(-0.10 * ymax, ymax)

    # Shear-direction arrows along the deep line (true compass display angle).
    step = max(1, int(np.isfinite(dmag).sum()) // 26)
    xi = [i for i in range(len(x)) if fin[i]][::step]
    if xi:
        q_shear = ax.quiver(x[xi], dmag[xi], np.ones(len(xi)), np.zeros(len(xi)),
                            angles=(90.0 - ddir[xi]), scale=22, scale_units="width",
                            width=0.0038, color="white", zorder=6)
        q_shear.set_path_effects([pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()])

    # Storm-motion arrows near the bottom (blue, black-outlined; labeled in the legend).
    yb = -0.06 * ymax
    mb = max(1, len(x) // 26)
    xs = x[::mb]
    q_motion = ax.quiver(xs, np.full(len(xs), yb), np.ones(len(xs)), np.zeros(len(xs)),
                         angles=(90.0 - mo_dir[::mb]), scale=26, scale_units="width",
                         width=0.0038, color=GLASS_ACCENT, zorder=4)
    q_motion.set_path_effects([pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()])

    # Best-track intensity (dashed, right axis).
    gv = np.isfinite(bd["vmax"]) & (bd["vmax"] > 0)
    ax2.plot(x[gv], bd["vmax"][gv], color="white", lw=2.0, ls="--", zorder=3,
             path_effects=[pe.withStroke(linewidth=3.5, foreground="black")])
    ax2.set_ylim(0, max(160.0, (float(np.nanmax(bd["vmax"])) + 20) if gv.any() else 160.0))

    # CIMSS live snapshot validation dot.
    if snap:
        ax.plot(mdates.date2num(datetime.now(UTC)), snap["vmag_kt"], marker="*",
                ms=19, color="#FF3DFF", mec="white", mew=1.1, zorder=8)

    ax.set_ylabel("Vertical Wind Shear (kt)", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax2.set_ylabel("Best-Track Intensity (kt)", weight="bold",
                   color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.set_xlabel("Date (UTC)", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    _zulu_date_axis(ax)
    ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)
    ax.set_xlim(x.min() - 0.4, x.max() + 0.4)
    for a in (ax, ax2):
        for sp in a.spines.values():
            sp.set_color(GLASS_ACCENT); sp.set_linewidth(2.0)
    ax2.tick_params(colors="white")

    # Two rows under the date axis (inside the frame the legend sat on the
    # first fixes): the deep-layer line beside the favorability key it is
    # colored by, then everything else. Legends fill column by column, so the
    # rows are interleaved, and blanks keep the grid a full 2 x 6.
    fav = [Patch(facecolor=c, edgecolor="none", label=lab) for _, _, c, lab in _SHEAR_BINS]
    deep = [Line2D([0], [0], color="#888", lw=3.6, label="Deep-Layer Shear (200–850)")] + fav
    rest = [Line2D([0], [0], color="#1E90FF", lw=2.2, label="Mid-Layer Shear (500–850)"),
            Line2D([0], [0], color="white", lw=2.0, ls="--", label="Best-Track Intensity"),
            Line2D([0], [0], color="white", lw=0, marker=r"$\rightarrow$",
                   markersize=16, label="Shear Direction"),
            Line2D([0], [0], color=GLASS_ACCENT, lw=0, marker=r"$\rightarrow$",
                   markersize=16, label="Storm Motion")]
    if snap:
        rest.append(Line2D([0], [0], marker="*", color="none", markerfacecolor="#FF3DFF",
                           markeredgecolor="white", ms=13, label="CIMSS shear (now)"))
    rest += [Line2D([], [], lw=0, label="") for _ in range(len(deep) - len(rest))]
    handles = [h for pair in zip(deep, rest) for h in pair]
    leg = _legend_under_axis(fig, ax, handles, ncol=len(deep), style=style_legend,
                             framealpha=0.9, fontsize=8.5)
    _finalize_plot([ax, ax2], [ax, ax2], [leg])

    title = f"Vertical Wind Shear & Intensity Trend  —  {name} ({ids['short']}, {ids['year']})"
    try:
        frost_header(fig, title, x0=0.07, x1=ax.get_position().x1)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)

    # FrostByte watermark, bottom-left inside the chart panel.
    if draw_map_watermark:
        draw_map_watermark(ax)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    fig.savefig(out_path, dpi=200, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Success: shear {name} ({ids['atcf']}) -> {out_path} "
          f"({nf} new GFS cycles computed)")
    return True


# =============================================================================
#  Dvorak trend  (ADT scene-typed CI curve + AiDT, dual T#/MSW axes)
# =============================================================================
# Standard Dvorak CI <-> MSW (kt) table -- locks the twin axis (matches CIMSS ticks).
_DV_CI = np.array([1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, 6.5, 7.0, 7.5, 8.0, 8.5, 9.0])
_DV_KT = np.array([25, 25, 30, 35, 45, 55, 65, 77, 90, 102, 115, 127, 140, 155, 170, 185, 200])


def _ci_to_kt(ci):
    return float(np.interp(ci, _DV_CI, _DV_KT))


def _kt_to_ci(kt):
    return float(np.interp(kt, _DV_KT, _DV_CI))       # _DV_KT is monotonic increasing


# ADT scene token -> (legend category, color).
_SCENE_CAT = {
    "EYE": ("Eye", "#FF2020"), "PINHLE": ("Eye", "#FF2020"),
    "MEYE": ("Eye", "#FF2020"), "LGEYE": ("Eye", "#FF2020"),
    "IRRCDO": ("CDO", "#2A6BFF"), "UNIFRM": ("CDO", "#2A6BFF"),
    "CDO": ("CDO", "#2A6BFF"), "EMBC": ("CDO", "#2A6BFF"),
    "CRVBND": ("Curved Band", "#22DD22"), "SHEAR": ("Shear", "#1E7A1E"),
}
_SCENE_LEGEND = [("Eye", "#FF2020"), ("CDO", "#2A6BFF"),
                 ("Curved Band", "#22DD22"), ("Shear", "#1E7A1E")]


def _scene_color(rec):
    if rec.get("land") or not rec.get("scene"):
        return ("Land", "#9AA0A6")
    return _SCENE_CAT.get(rec["scene"], ("CDO", "#2A6BFF"))


def fetch_adt_scenes(ids):
    """Parse the ADT list: per fix {t, ci, adjT, vmax, scene, land}."""
    try:
        txt = _get(f"{SSEC}/adt/{ids['short']}-list.txt")
    except Exception as e:
        _dbg(f"ADT list unavailable: {e}")
        return []
    recs = []
    for ln in txt.splitlines():
        p = ln.split()
        if len(p) < 5 or not re.match(r"^\d{4}[A-Za-z]{3}\d{2}$", p[0]):
            continue
        try:
            t = _parse_cimss_dt(p[0], p[1])
        except Exception:
            continue

        def _n(i):
            try:
                v = float(p[i]); return v if np.isfinite(v) else None
            except Exception:
                return None
        ci = _n(2)
        # The ADT list writes CI=0.0 / Vmax=0.0 / adjT=0.0 (scene N/A) as its "no
        # fix this frame" sentinel -- bad image, data gap, or no classifiable
        # scene. Dvorak CI is floored at 1.0, so a sub-1.0 value is never a real
        # estimate; drop the record. Left in, _n() passes the finite 0.0 through
        # and the CI/adjT lines plot AT 0.0, i.e. spike straight down to the y=1
        # floor and back (same failure as a missing ob plotted as a real 0 --
        # cf. the meteogram, where missing METAR temp/dewpoint are coerced to NaN
        # and dropped rather than drawn). Dropping keeps the trend continuous.
        if ci is None or ci < 1.0:
            continue
        m = re.search(r"\b(EYE|PINHLE|MEYE|LGEYE|CRVBND|IRRCDO|UNIFRM|EMBC|CDO|SHEAR)\b", ln)
        recs.append({"t": t, "ci": ci, "adjT": _n(6), "vmax": _n(4),
                     "scene": m.group(1) if m else None,
                     "land": "LAND" in ln.upper() or m is None})
    _dbg(f"ADT scenes: {len(recs)}")
    return recs


def fetch_aidt(ids):
    """Parse the AiDT listing: per fix {t, adt, aidt, best} (Vmax kt)."""
    try:
        txt = _get(f"{SSEC}/adt/AiDT/{ids['short']}.listing.txt")
    except Exception as e:
        _dbg(f"AiDT unavailable: {e}")
        return []
    recs = []
    for ln in txt.splitlines():
        p = ln.split()
        if len(p) < 5 or not re.match(r"^\d{8}$", p[0]):
            continue
        try:
            t = datetime.strptime(p[0] + p[1].zfill(6), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        except Exception:
            continue

        def _n(i):
            try:
                return float(p[i])
            except Exception:
                return None
        recs.append({"t": t, "adt": _n(2), "aidt": _n(3), "best": _n(4)})
    _dbg(f"AiDT: {len(recs)}")
    return recs


def plot_dvorak(ids, out_path):
    from matplotlib.lines import Line2D
    _dbg(f"dvorak: {ids['atcf']} ({ids['short']})")
    adt = fetch_adt_scenes(ids)
    aidt = fetch_aidt(ids)
    bd = fetch_bdeck(ids["atcf"])
    if not adt and not aidt:
        print(f"SCRIPT FAILED: no ADT/AiDT data for {ids['atcf']}.")
        return False
    name = (bd or {}).get("name") or ids["short"]

    fig = plt.figure(figsize=(13, 8.5))
    fig.set_facecolor(FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.12, 0.86, 0.78])
    ax.set_facecolor(AXES_BG_COLOR)
    ax2 = ax.twinx()

    # ADT CI curve, colored by scene type (dashed over land).
    if adt:
        xt = np.array([mdates.date2num(r["t"]) for r in adt])
        ci = np.array([r["ci"] for r in adt])
        segs, cols, styles = [], [], []
        for i in range(len(adt) - 1):
            _, c = _scene_color(adt[i])
            segs.append([(xt[i], ci[i]), (xt[i + 1], ci[i + 1])])
            cols.append(c)
            styles.append((0, (4, 3)) if adt[i].get("land") or not adt[i].get("scene") else "solid")
        ax.add_collection(LineCollection(segs, colors=cols, linewidths=3.2,
                                         linestyles=styles, zorder=5))
        adjT = np.array([r["adjT"] if r["adjT"] is not None else np.nan for r in adt])
        ax.plot(xt, adjT, color="#00E5FF", lw=1.0, zorder=4)      # ADT T# Adj (thin cyan)

    # AiDT (purple) + best-track (black) on the same CI axis (kt -> CI).
    if aidt:
        xa = np.array([mdates.date2num(r["t"]) for r in aidt])
        ax.plot(xa, [(_kt_to_ci(r["aidt"]) if r["aidt"] else np.nan) for r in aidt],
                color="#B24BF3", lw=2.0, zorder=4)
        ax.plot(xa, [(_kt_to_ci(r["best"]) if r["best"] else np.nan) for r in aidt],
                color="white", lw=2.4, zorder=3,
                path_effects=[pe.withStroke(linewidth=4.0, foreground="black")])
    elif bd:
        xb = np.array([mdates.date2num(t) for t in bd["time"]])
        ax.plot(xb, [(_kt_to_ci(v) if v > 0 else np.nan) for v in bd["vmax"]],
                color="white", lw=2.4, zorder=3,
                path_effects=[pe.withStroke(linewidth=4.0, foreground="black")])

    ax.set_ylim(1, 9)
    ax.set_yticks(range(1, 10))
    ax.set_ylabel("Dvorak  T# / CI#", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax.set_xlabel("Date (UTC)", weight="bold",
                  color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    _zulu_date_axis(ax)
    ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)

    # Right axis = MSW (kt) via the Dvorak table: ticks at 0.5-CI steps, labeled in kt.
    ax2.set_ylim(1, 9)
    ci2 = np.arange(1.5, 9.001, 0.5)
    ax2.set_yticks(ci2)
    ax2.set_yticklabels([str(int(round(_ci_to_kt(c)))) for c in ci2])
    ax2.set_ylabel("MSW (kt, Dvorak scale)", weight="bold",
                   color=GLASS_ACCENT, path_effects=TEXT_OUTLINE)
    ax2.tick_params(colors="white")

    xs = [mdates.date2num(r["t"]) for r in (adt or aidt)]
    ax.set_xlim(min(xs) - 0.4, max(xs) + 0.4)
    for a in (ax, ax2):
        for sp in a.spines.values():
            sp.set_color(GLASS_ACCENT); sp.set_linewidth(2.0)

    # --- COMBINED LEGEND: one strip under the date axis (it was a column
    # inside the plot, over the CI curve). A row per group -- the intensity
    # curves, then the ADT scene-type color key -- each led by its bold,
    # handle-less header. Legends fill column by column, so the rows are
    # interleaved, and blanks keep the grid a full 2 x 6.
    scene_h = [Line2D([0], [0], color=c, lw=3.2, label=lab) for lab, c in _SCENE_LEGEND]
    scene_h.append(Line2D([0], [0], color="#9AA0A6", lw=2.4, ls=(0, (4, 3)), label="Land"))
    other_h = [Line2D([0], [0], color="#00E5FF", lw=1.4, label="ADT T# Adj"),
               Line2D([0], [0], color="#B24BF3", lw=2.0, label="AiDT"),
               Line2D([0], [0], color="white", lw=2.4, label="Best Track")]
    _HDRS = ("Other Intensities", "ADT Scene Types")
    def _hdr(text):                        # blank-handle entry used as a group header
        return Line2D([], [], linestyle="none", marker="none", label=text)
    top, bottom = [_hdr(_HDRS[0]), *other_h], [_hdr(_HDRS[1]), *scene_h]
    top += [Line2D([], [], lw=0, label="") for _ in range(len(bottom) - len(top))]
    handles = [h for pair in zip(top, bottom) for h in pair]
    leg = _legend_under_axis(fig, ax, handles, ncol=len(bottom), style=style_legend,
                             framealpha=0.9, fontsize=8.5)
    for t in leg.get_texts():              # bold the two group headers
        if t.get_text() in _HDRS:
            t.set_fontweight("bold")
    _finalize_plot([ax, ax2], [ax], [leg])

    title = f"Dvorak Intensity Trend  —  {name} ({ids['short']}, {ids['year']})"
    try:
        frost_header(fig, title, x0=0.07, x1=ax.get_position().x1)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)

    # FrostByte watermark, bottom-left inside the chart panel.
    if draw_map_watermark:
        draw_map_watermark(ax)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    fig.savefig(out_path, dpi=200, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Success: dvorak {name} ({ids['atcf']}) -> {out_path}")
    return True


# =============================================================================
#  CLI
# =============================================================================
def _main(argv=None):
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(description="FrostByte TC diagnostics (consensus / shear / "
                                             "shear forecast).")
    ap.add_argument("mode", choices=["consensus", "consensus_mslp", "shear", "shearfcst",
                                     "dvorak"])
    ap.add_argument("storm", help="storm id/designation (e.g. WP092026, 09W)")
    ap.add_argument("--out", default=None, help="output PNG path")
    ap.add_argument("--year", default=None, help="override season year (default current)")
    ap.add_argument("--hoursfwd", type=int, default=0, help="(shear) forecast hours to extend")
    args = ap.parse_args(argv)

    ids = resolve_ids(args.storm, default_year=args.year)
    if ids is None:
        print(f"SCRIPT FAILED: '{args.storm}' is not a recognizable storm id.")
        return 1
    out = args.out or os.path.join(OUTPUT_DIR, f"tc_{args.mode}_{ids['atcf']}.png")

    if args.mode == "consensus":
        ok = plot_consensus(ids, out, metric="vmax")
    elif args.mode == "consensus_mslp":
        ok = plot_consensus(ids, out, metric="mslp")
    elif args.mode == "dvorak":
        ok = plot_dvorak(ids, out)
    elif args.mode == "shearfcst":
        # The forward half of the shear trend: SHIPS + GFS + ECMWF IFS/AIFS
        # along the official track (tc_shear_fcst.py).
        import tc_shear_fcst
        ok = tc_shear_fcst.plot_shear_forecast(ids, out)
    else:
        ok = plot_shear(ids, out, hoursfwd=args.hoursfwd)
    if ok == NOTHING:
        return EXIT_NOTHING
    if ok:
        # Emit the path in the form the GUI's DYNAMIC_CONUS preview picker matches.
        print(f"Saved: {os.path.abspath(out)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_main())
