"""FrostByte Daily Climate Report — gauge-style CLI product visualizer.

One poster per NWS CLI (CLImate report) site: high/low temperature gauges set
against the site's own period-of-record climatology (avg, +/-sigma bands,
median, 10th-90th percentiles, records) plus percent-of-normal precipitation
bars for the day / month / year — the same read as IEM autoplot #218, restyled
for the FrostByte suite and selectable BY STATE instead of by WFO.

Data:
  * Observations / normals / records — the NWS CLI text product, parsed by the
    IEM (mesonet.agron.iastate.edu/geojson/cli.py) — keyless.
  * Sigma bands / median / percentiles — ACIS (data.rcc-acis.org) period-of-
    record daily highs/lows for the site, cached ~3 weeks per station.

CLI:
  python climate_report.py --state GA                 # every CLI site in GA
  python climate_report.py --state GA --station KFTY  # one site
  python climate_report.py --state GA --date 2026-07-26
  python climate_report.py --list                     # states + site counts

The state/station catalog the GUI pickers use lives in fb_cli_stations.py
(auto-generated snapshot). Regenerate it with:
  python -c "import climate_report; climate_report.regen_station_catalog()"
"""

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.patches import Wedge, Arc, FancyBboxPatch
import matplotlib.colors as mcolors
import numpy as np
import requests
import argparse
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, date as _date

# --- FrostByte portable paths (auto-added) ---
import sys as _sys
_fb_root = os.environ.get('FROSTBYTE_HOME') or os.path.dirname(os.path.abspath(__file__))
while not os.path.isfile(os.path.join(_fb_root, 'fb_paths.py')) and _fb_root != os.path.dirname(_fb_root):
    _fb_root = os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_paths
# --- end FrostByte paths ---

try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

try:
    import fb_cli_stations
except Exception:
    fb_cli_stations = None

# Shared glass title bar + emblem (the suite-wide header chokepoint). Heavy
# import (cartopy et al.) but the established pattern for chart products
# (space_wx, radio_hf); guarded so a broken weather_maps still leaves this
# product rendering with its flat fallback header.
try:
    import weather_maps as wm
except Exception:
    wm = None

# The broadcast-banner primitives the header itself draws with. The panel
# plates borrow them so a panel title bar wears the same gel as the header
# instead of the older flat gel language.
try:
    import fb_banner
except Exception:
    fb_banner = None

IEM_CLI_URL = "https://mesonet.agron.iastate.edu/geojson/cli.py"
ACIS_URL = "https://data.rcc-acis.org/StnData"
UA = {"User-Agent": "FrostByte METOC (climate_report.py)"}

FIG_BG = '#121212'
ACCENT_CYAN = '#00BFFF'
TXT_DIM = '#9AA0A6'
# Gauge band colors, cold -> hot (mirrors the classic climate-gauge read).
BAND_COLS = ['#20303f', '#1565C0', '#9CCC65', '#EF8C00', '#C62828']

ICON_DIR = os.path.join(fb_paths.ICONS_DIR, "new icons")
LOGO_PATH = os.path.join(ICON_DIR, "frostbyte_metoc_icon.png")

# White body text carries a CYAN halo (the suite's accent) rather than the usual
# black one — it reads as backlit against the dark poster. Text that is already
# colored keeps the black outline: a cyan rim around cyan/green digits is just
# mush.
_OUTLINE = [pe.withStroke(linewidth=3.0, foreground=ACCENT_CYAN)]
_OUTLINE_THIN = [pe.withStroke(linewidth=2.0, foreground=ACCENT_CYAN)]
_OUTLINE_DARK = [pe.withStroke(linewidth=1.4, foreground='black')]
_OUTLINE_FINE = [pe.withStroke(linewidth=1.0, foreground='black')]  # 7-8 pt credits


def _text_frac_w(fig, s, fs, weight='bold'):
    """Width of `s` at `fs` points as a figure fraction (measured when fb_banner
    is around, estimated otherwise)."""
    if fb_banner is not None:
        try:
            return fb_banner.text_frac_w(fig, s, fs, weight=weight)
        except Exception:
            pass
    return (len(s) * fs * 0.62) / (fig.get_size_inches()[0] * 72.0)


def _glass_plate(fig, x, y, w, h, left_text, right_text=None,
                 right_color='white'):
    """Panel title bar in the header's broadcast language: the same glossy cyan
    gel bar (fb_banner's _bar) with an uppercase title on the left, and the stat
    readout riding a BLACK gel chip at the right end — the banner's own two-tone
    pairing inverted, so the readout reads off the cyan instead of tinting into
    it. Falls back to the older flat gel plate if fb_banner is unavailable."""
    fw, fh = fig.get_size_inches()
    h_in = h * fh
    bar = None
    if fb_banner is not None:
        try:
            bar = fb_banner._bar(fig, x, y, w, h, ACCENT_CYAN,
                                 shine_alpha=0.60, shine_y=0.97)
        except Exception:
            bar = None
    if bar is None:
        axb = fig.add_axes([x, y, w, h], zorder=30)
        axb.set_axis_off(); axb.set_xlim(0, 1); axb.set_ylim(0, 1)
        axb.add_patch(FancyBboxPatch(
            (0.003, 0.04), 0.994, 0.92,
            boxstyle="round,pad=0,rounding_size=0.06",
            transform=axb.transAxes, facecolor='#11314d',
            edgecolor=ACCENT_CYAN, linewidth=1.6))
        axb.plot([0.02, 0.98], [0.90, 0.90], color='white', alpha=0.4,
                 lw=1.0, transform=axb.transAxes)

    # Type scales off the plate height, the way the banner's does off its own,
    # so the plates stay in proportion if the poster is ever resized.
    cy = y + h / 2
    pad_x = (0.30 * h_in) / fw
    ts = max(9, int(round(0.55 * h_in * 72)))
    fig.text(x + pad_x, cy, (left_text or '').upper(), color='white',
             fontsize=ts, fontweight='bold', ha='left', va='center', zorder=33,
             path_effects=[pe.withStroke(linewidth=max(2, ts / 6.0),
                                         foreground='black')])
    if right_text:
        cs = max(8, int(round(0.44 * h_in * 72)))
        bw = _text_frac_w(fig, right_text, cs) + 2 * pad_x
        bh = h * 0.72
        bx = x + w - bw - (0.22 * h_in) / fw
        if fb_banner is not None:
            try:
                fb_banner._bar(fig, bx, cy - bh / 2, bw, bh, 'black',
                               shine_alpha=0.30, shine_y=0.95, zorder=33)
            except Exception:
                pass
        # The chip is black, so its readout joins the cyan-halo family; the
        # title above stays black-outlined — a cyan rim on a cyan bar is
        # invisible.
        fig.text(bx + bw / 2, cy, right_text, color=right_color, fontsize=cs,
                 fontweight='bold', ha='center', va='center', zorder=34,
                 path_effects=[pe.withStroke(linewidth=max(2, cs / 6.0),
                                             foreground=ACCENT_CYAN)])


def _header_bottom(fig):
    """Bottom edge (figure fraction) of whatever header actually drew, so the
    panel plates can hang off it. The broadcast banner sizes itself from the
    figure WIDTH, so it grew past the hardcoded y the plates used to sit at and
    swallowed their top edges."""
    if fb_banner is not None and getattr(wm, 'BANNER_THEME', False):
        b = getattr(fb_banner, 'LAST_BOTTOM', None)
        if b:
            return float(b)
    return 0.995 - 0.052 - 0.024      # classic gel bar + the byline under it


def _dim(color, keep=0.24):
    """Fade a band color toward the figure background (the 'unfilled' track)."""
    c = np.array(mcolors.to_rgb(color))
    b = np.array(mcolors.to_rgb(FIG_BG))
    return mcolors.to_hex(b + (c - b) * keep)


# ---------------------------------------------------------------------------
# Data plumbing
# ---------------------------------------------------------------------------
def _num(v):
    """CLI JSON value -> float, or None. 'T' (trace) counts as 0.0 for math."""
    if v is None or v == 'M':
        return None
    if v == 'T':
        return 0.0
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _fmt_in(v):
    """CLI precip/snow value -> display string (keeps T/M verbatim)."""
    if v is None or v == 'M':
        return 'M'
    if v == 'T':
        return 'T'
    try:
        return f"{float(v):.2f}\""
    except (TypeError, ValueError):
        return 'M'


def _fmt_clock(t):
    """CLI '129 PM' / '1240 AM' -> '1:29 PM'. Anything odd passes through."""
    if not t or t == 'M':
        return None
    parts = str(t).strip().split()
    if len(parts) == 2 and parts[0].isdigit() and len(parts[0]) in (3, 4):
        return f"{parts[0][:-2]}:{parts[0][-2:]} {parts[1]}"
    return str(t)


def _years_str(yrs):
    if not yrs:
        return ""
    return "/".join(str(y) for y in yrs[:3])


def fetch_cli_features(day):
    """All CLI reports valid on `day` (a date), deduped one-per-station."""
    r = requests.get(IEM_CLI_URL, params={"dt": day.strftime("%Y-%m-%d")},
                     headers=UA, timeout=60)
    r.raise_for_status()
    feats = r.json().get("features", [])
    best = {}
    for f in feats:
        p = f.get("properties", {})
        sid = p.get("station")
        if sid and (sid not in best or str(p.get("product", "")) >
                    str(best[sid].get("product", ""))):
            best[sid] = p
    return best


def pick_report_day(state, want=None):
    """Resolve the report date and return (day, {station: props} for state).

    Default is "latest complete": today's reports if the state has at least as
    many sites reporting as yesterday (evening CLIs), else yesterday's.
    """
    if want is not None:
        feats = fetch_cli_features(want)
        return want, {k: v for k, v in feats.items() if v.get("state") == state}
    today = _date.today()
    candidates = []
    for day in (today, today - timedelta(days=1), today - timedelta(days=2)):
        try:
            feats = fetch_cli_features(day)
        except Exception as e:
            print(f"[WARN] CLI feed fetch failed for {day}: {e}")
            continue
        mine = {k: v for k, v in feats.items() if v.get("state") == state}
        candidates.append((day, mine))
        if len(candidates) == 2:
            break
    if not candidates:
        raise SystemExit("Could not reach the IEM CLI feed.")
    if len(candidates) == 2 and len(candidates[0][1]) < len(candidates[1][1]):
        return candidates[1]
    return candidates[0]


def fetch_acis_por(station):
    """Full period-of-record daily maxt/mint for `station` (ICAO id), cached.

    Returns {'meta': ..., 'data': [[date, maxt, mint], ...]} or None.
    """
    cache_dir = os.path.join(fb_paths.CACHE_DIR, "climate_report")
    os.makedirs(cache_dir, exist_ok=True)
    cpath = os.path.join(cache_dir, f"acis_{station}.json")
    try:
        if os.path.isfile(cpath) and (time.time() - os.path.getmtime(cpath)
                                      < 21 * 86400):
            with open(cpath) as f:
                return json.load(f)
    except Exception:
        pass
    body = {"sid": station, "sdate": "por", "edate": "por",
            "elems": [{"name": "maxt"}, {"name": "mint"}],
            "meta": ["name", "state", "valid_daterange"]}
    try:
        r = requests.post(ACIS_URL, json=body, headers=UA, timeout=90)
        r.raise_for_status()
        d = r.json()
        if not d.get("data"):
            return None
        try:
            with open(cpath, "w") as f:
                json.dump(d, f)
        except Exception:
            pass
        return d
    except Exception as e:
        print(f"[WARN] ACIS fetch failed for {station}: {e}")
        return None


def day_climatology(acis, month, dom):
    """Per-element stats for one calendar day across the POR.

    Returns {'maxt': {...}, 'mint': {...}, 'y0': int, 'y1': int} or None.
    Each element dict: n, mean, sd, median, p10, p90, vmin, vmin_years,
    vmax, vmax_years.
    """
    if not acis:
        return None
    key = f"{month:02d}-{dom:02d}"
    out = {}
    for col, name in ((1, 'maxt'), (2, 'mint')):
        vals, years = [], []
        for row in acis.get("data", []):
            if row[0][5:10] != key:
                continue
            try:
                v = float(row[col])
            except (TypeError, ValueError):
                continue
            vals.append(v)
            years.append(int(row[0][:4]))
        if len(vals) < 15:
            return None
        a = np.array(vals, dtype=float)
        vmin_i, vmax_i = int(np.argmin(a)), int(np.argmax(a))
        out[name] = {
            "n": len(vals),
            "mean": float(a.mean()),
            "sd": max(float(a.std()), 1.0),
            "median": float(np.median(a)),
            "p10": float(np.percentile(a, 10)),
            "p90": float(np.percentile(a, 90)),
            "vmin": float(a.min()),
            "vmin_years": [y for y, v in zip(years, vals) if v == a.min()],
            "vmax": float(a.max()),
            "vmax_years": [y for y, v in zip(years, vals) if v == a.max()],
        }
    yrs = [int(r[0][:4]) for r in acis.get("data", [])[:1]] + \
          [int(r[0][:4]) for r in acis.get("data", [])[-1:]]
    out["y0"], out["y1"] = (min(yrs), max(yrs)) if yrs else (None, None)
    return out


# ---------------------------------------------------------------------------
# Gauge renderer
# ---------------------------------------------------------------------------
def _draw_gauge(ax, ob, ob_time, depart, center, sd, marks,
                rec_left, rec_left_yrs, rec_right, rec_right_yrs):
    """One semicircular climate gauge (its title + avg readout live on the
    panel's glass plate, drawn by render_station).

    center/sd     -- climatological mean + stdev that set the band geometry
                     (a fallback σ when the site has no ACIS climatology; the
                     poster carries a figure-level note in that case).
    marks         -- dict with optional 'median', 'p10', 'p90' values.
    rec_left/right-- record values annotated at the cool/warm arc ends.
    """
    ax.set_aspect('equal')
    ax.set_xlim(-1.72, 1.72)
    ax.set_ylim(-0.52, 1.52)
    ax.axis('off')

    lo = center - 2.6 * sd
    hi = center + 2.6 * sd
    if ob is not None:
        lo = min(lo, ob - 0.35 * sd)
        hi = max(hi, ob + 0.35 * sd)
    span = hi - lo

    def ang(v):
        return 180.0 * (hi - v) / span

    def xy(v, r):
        a = math.radians(ang(np.clip(v, lo, hi)))
        return r * math.cos(a), r * math.sin(a)

    # Digital fill gauge: the full climatology arc sits underneath as a dim
    # track, and only the sweep from the cool end up to the observed value
    # lights up in the live band colors.
    bounds = [lo, center - 2 * sd, center - sd, center + sd,
              center + 2 * sd, hi]
    for i in range(5):
        b0, b1 = max(bounds[i], lo), min(bounds[i + 1], hi)
        if b1 <= b0:
            continue
        ax.add_patch(Wedge((0, 0), 1.0, ang(b1), ang(b0), width=0.40,
                           facecolor=_dim(BAND_COLS[i]), edgecolor='none',
                           zorder=3))
        if ob is not None and ob > b0:
            f1 = min(b1, ob)
            ax.add_patch(Wedge((0, 0), 1.0, ang(f1), ang(b0), width=0.40,
                               facecolor=BAND_COLS[i], edgecolor='none',
                               zorder=3.5))

    # Segment ticks carved across the whole arc (background-colored radial
    # gaps) give it the digital-cluster read; sigma boundaries cut deeper.
    for i in range(1, 40):
        v = lo + span * i / 40.0
        a = math.radians(ang(v))
        ax.plot([0.60 * math.cos(a), 1.0 * math.cos(a)],
                [0.60 * math.sin(a), 1.0 * math.sin(a)],
                color=FIG_BG, lw=1.2, zorder=3.7, solid_capstyle='butt')
    for v in bounds[1:5]:
        if lo < v < hi:
            a = math.radians(ang(v))
            ax.plot([0.60 * math.cos(a), 1.0 * math.cos(a)],
                    [0.60 * math.sin(a), 1.0 * math.sin(a)],
                    color=FIG_BG, lw=2.6, zorder=3.7, solid_capstyle='butt')

    # Thin rims top and bottom of the track finish the instrument face.
    for d in (2.0, 1.2):
        ax.add_patch(Arc((0, 0), d, d, theta1=0, theta2=180,
                         edgecolor='#455A64', lw=1.0, zorder=3.8))

    # Percentile / median / average marks inside the band.
    def _radial(v, r0, r1, color, lw, z=4):
        a = math.radians(ang(np.clip(v, lo, hi)))
        ax.plot([r0 * math.cos(a), r1 * math.cos(a)],
                [r0 * math.sin(a), r1 * math.sin(a)],
                color=color, lw=lw, zorder=z, solid_capstyle='butt')

    if marks.get('p10') is not None:
        _radial(marks['p10'], 0.60, 1.0, 'white', 1.6)
        _radial(marks['p90'], 0.60, 1.0, 'white', 1.6)
    if marks.get('median') is not None:
        _radial(marks['median'], 0.60, 1.02, '#FF5252', 2.2, z=5)
    _radial(center, 0.60, 1.06, ACCENT_CYAN, 2.4, z=6)

    # Record ticks clipped to the arc ends (dark red slivers, like the ends
    # of the classic gauge).
    for rec in (rec_left, rec_right):
        if rec is not None:
            _radial(rec, 0.94, 1.10, '#FF1744', 2.6, z=6)

    # Sigma boundary labels: value outside the arc, sigma symbol riding the
    # band itself (the center is now the digital readout's space).
    for v, lab, inside in ((bounds[1], '-2σ', bounds[0]),
                           (bounds[2], '-σ', bounds[1]),
                           (bounds[3], 'σ', bounds[4]),
                           (bounds[4], '2σ', bounds[5])):
        if not (lo <= v <= hi):
            continue
        x, y = xy(v, 1.16)
        ax.text(x, y, f"{v:.0f}", ha='center', va='center', fontsize=10,
                color='white', fontweight='bold', path_effects=_OUTLINE_THIN)
        x, y = xy((v + np.clip(inside, lo, hi)) / 2.0, 0.80)
        ax.text(x, y, lab, ha='center', va='center', fontsize=8.5,
                color='white', style='italic', zorder=6,
                path_effects=_OUTLINE_THIN)

    # Glowing leading edge where the fill stops (the old yellow needle,
    # reborn as the sweep cursor).
    if ob is not None:
        a = math.radians(ang(np.clip(ob, lo, hi)))
        x0, y0 = 0.56 * math.cos(a), 0.56 * math.sin(a)
        x1, y1 = 1.05 * math.cos(a), 1.05 * math.sin(a)
        for lw, alpha in ((11, 0.10), (6.5, 0.25), (3.2, 1.0)):
            ax.plot([x0, x1], [y0, y1], color='#FFE24A', lw=lw, alpha=alpha,
                    zorder=7, solid_capstyle='round')

    # Digital readout in the open center of the arc.
    if ob is not None:
        ax.text(0, 0.30, f"{ob:.0f}°F", ha='center', va='center',
                fontsize=24, fontweight='bold', color='white',
                path_effects=_OUTLINE)
        line2 = []
        if ob_time:
            line2.append(f"@ {ob_time} LST")
        if depart is not None:
            sign = '+' if depart > 0 else ''
            line2.append(f"({sign}{depart:.0f}° vs nml)")
        if line2:
            ax.text(0, 0.075, "  ".join(line2), ha='center', va='center',
                    fontsize=8.5, color=TXT_DIM, path_effects=_OUTLINE_DARK)
    else:
        ax.text(0, 0.30, "Missing", ha='center', va='center', fontsize=16,
                fontweight='bold', color=TXT_DIM, path_effects=_OUTLINE_DARK)

    # Record annotations at the arc ends.
    def _rec_text(x, val, yrs, halign):
        s = "Record: Missing" if val is None else f"Record: {val:.0f}°F"
        y_s = _years_str(yrs) if val is not None else ""
        ax.text(x, -0.14, s + (f"\n{y_s}" if y_s else ""), ha=halign,
                va='top', fontsize=8.5, color='#CFD8DC', linespacing=1.2,
                path_effects=_OUTLINE_DARK)

    _rec_text(-1.66, rec_left, rec_left_yrs, 'left')
    _rec_text(1.66, rec_right, rec_right_yrs, 'right')


# ---------------------------------------------------------------------------
# Precipitation panel
# ---------------------------------------------------------------------------
def _draw_precip(ax, p):
    """Percent-of-normal bars for Day / Month / Since Jan 1 (or Jul 1)."""
    ax.set_facecolor('none')
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([])
    ax.set_yticks([])

    # (label, ob, normal) triples; year period prefers Jan 1, falls back to
    # the Jul 1 water year some sites carry instead.
    cols = [("Day", p.get('precip'), p.get('precip_normal'))]
    cols.append(("Month", p.get('precip_month'), p.get('precip_month_normal')))
    if p.get('precip_jan1') not in (None, 'M'):
        cols.append(("Since Jan 1", p.get('precip_jan1'), p.get('precip_jan1_normal')))
    elif p.get('precip_jul1') not in (None, 'M'):
        cols.append(("Since Jul 1", p.get('precip_jul1'), p.get('precip_jul1_normal')))
    else:
        cols.append(("Since Jan 1", 'M', 'M'))

    pcts = []
    for _lab, ob, nml in cols:
        ob_n, nml_n = _num(ob), _num(nml)
        pcts.append(None if (ob_n is None or not nml_n) else 100.0 * ob_n / nml_n)

    ymax = max([130.0] + [min(pc * 1.18, 340.0) for pc in pcts if pc is not None])
    ax.set_xlim(-0.55, 2.55)
    ax.set_ylim(0, ymax)

    ax.axhline(100, color='#B0BEC5', lw=1.7, zorder=2)
    ax.text(-0.53, 100, "100%", ha='left', va='bottom', fontsize=9,
            color='#B0BEC5', fontweight='bold', path_effects=_OUTLINE_DARK)
    ax.axhline(50, color='#546E7A', lw=1.0, ls=(0, (4, 3)), zorder=2)
    ax.text(-0.53, 50, "50%", ha='left', va='bottom', fontsize=8,
            color='#78909C', path_effects=_OUTLINE_FINE)

    for i, ((lab, ob, nml), pct) in enumerate(zip(cols, pcts)):
        if pct is not None:
            col = '#2E7D32' if pct >= 100 else '#00ACC1'
            h = min(pct, ymax)
            ax.bar(i, h, width=0.58, color=col, edgecolor='black',
                   linewidth=0.8, zorder=3)
            # Same segmented digital-fill language as the gauges.
            seg = ymax / 22.0
            yv = seg
            while yv < h:
                ax.plot([i - 0.29, i + 0.29], [yv, yv], color=FIG_BG,
                        lw=1.6, zorder=3.5, solid_capstyle='butt')
                yv += seg
            ax.text(i, h + ymax * 0.015, f"{pct:.0f}%", ha='center',
                    va='bottom', fontsize=11, fontweight='bold', color=col,
                    path_effects=_OUTLINE_DARK,
                    bbox=dict(boxstyle='round,pad=0.25', facecolor=FIG_BG,
                              edgecolor=col, linewidth=1.1))
        else:
            ax.text(i, 6, "n/a", ha='center', va='bottom', fontsize=9,
                    color=TXT_DIM, path_effects=_OUTLINE_DARK)
        second = f"Ob {_fmt_in(ob)} | " + (
            f"Rec {_fmt_in(p.get('precip_record'))}" if lab == "Day"
            else f"Nml {_fmt_in(nml)}")
        ax.text(i, -ymax * 0.045, lab, ha='center', va='top', fontsize=11,
                fontweight='bold', color='white', path_effects=_OUTLINE_THIN)
        ax.text(i, -ymax * 0.115, second, ha='center', va='top', fontsize=8.5,
                color=TXT_DIM, path_effects=_OUTLINE_DARK)



def _misc_lines(p):
    """Snow + wind/sky one-liners for the poster footer (only what exists)."""
    lines = []
    sn = [("Day", p.get('snow')), ("Month", p.get('snow_month')),
          ("Since Jul 1", p.get('snow_jul1'))]
    sn = [(lab, v) for lab, v in sn if v not in (None, 'M')]
    if sn and any(_num(v) or v == 'T' for _lab, v in sn):
        lines.append("Snow — " + "  ·  ".join(
            f"{lab}: {_fmt_in(v)}" for lab, v in sn))
    bits = []
    if _num(p.get('average_wind_speed')) is not None:
        bits.append(f"Avg wind {p['average_wind_speed']} mph")
    if _num(p.get('highest_gust_speed')) is not None:
        g = f"Peak gust {p['highest_gust_speed']:.0f} mph"
        if _num(p.get('highest_gust_direction')) is not None:
            g += f" @ {p['highest_gust_direction']:.0f}°"
        bits.append(g)
    if _num(p.get('average_sky_cover')) is not None:
        bits.append(f"Sky cover {100 * p['average_sky_cover']:.0f}%")
    if bits:
        lines.append("  ·  ".join(bits))
    return lines


# ---------------------------------------------------------------------------
# Poster assembly
# ---------------------------------------------------------------------------
def render_station(props, day):
    """Build the full poster figure for one station's CLI report."""
    sid = props['station']
    clim = day_climatology(fetch_acis_por(sid), day.month, day.day)

    high = _num(props.get('high'))
    low = _num(props.get('low'))
    hi_nml = _num(props.get('high_normal'))
    lo_nml = _num(props.get('low_normal'))

    fig = plt.figure(figsize=(14, 8.4), dpi=130)
    fig.patch.set_facecolor(FIG_BG)

    # Header: the suite's glass title bar (title left, valid date right,
    # emblem top-right, byline under the bar) with the source/climatology
    # line tucked under its left side. Flat logo+text fallback if
    # weather_maps could not import.
    title = f"Daily Climate Report — {props.get('name', sid)}  [{sid}]"
    por = ""
    if clim and clim.get('y0'):
        por = f"  ·  Climatology {clim['y0']}–{clim['y1']} " \
              f"(ACIS, n={clim['maxt']['n']} yrs)"
    sub = (f"NWS {props.get('wfo', '?')} CLI product via IEM{por}")
    if wm is not None:
        # Valid date rides the bar itself, so the sub-line skips it.
        wm.draw_glass_map_header(fig, title, day.strftime('%a %d %b %Y'),
                                 x0=0.015, width=0.975, tray=None,
                                 badge_text="FROSTBYTE", ax=None)
        # Source/climatology line: it used to sit at 0.936, which the banner
        # now covers — it rides the bottom credits instead.
        fig.text(0.01, 0.030, sub, fontsize=8, color='#607D8B',
                 ha='left', va='bottom', path_effects=_OUTLINE_FINE)
    else:
        try:
            logo = plt.imread(LOGO_PATH)
            lax = fig.add_axes([0.012, 0.878, 0.075, 0.108])
            lax.imshow(logo)
            lax.axis('off')
        except Exception:
            pass
        fig.text(0.098, 0.962, title.upper(), fontsize=19, fontweight='bold',
                 color='white', va='center', path_effects=_OUTLINE_THIN)
        fig.text(0.098, 0.922, f"For {day.strftime('%A, %B %d %Y')}  ·  {sub}",
                 fontsize=10.5, color=TXT_DIM, va='center',
                 path_effects=_OUTLINE_DARK)

    # Gauges (left column).
    ax_hi = fig.add_axes([0.015, 0.435, 0.47, 0.43])
    ax_lo = fig.add_axes([0.015, 0.015, 0.47, 0.43])

    def _gauge_for(ax, ob, ob_time, depart, nml, rec, rec_yrs, elem,
                   record_side):
        """Draw one gauge; returns the climatological avg for its plate."""
        st = clim[elem] if clim else None
        center = st['mean'] if st else (nml if nml is not None else ob)
        sd = st['sd'] if st else 5.0
        if center is None:
            ax.axis('off')
            ax.text(0.5, 0.5, "no data", transform=ax.transAxes,
                    ha='center', va='center', color=TXT_DIM, fontsize=13,
                    path_effects=_OUTLINE_DARK)
            return None
        marks = ({'median': st['median'], 'p10': st['p10'], 'p90': st['p90']}
                 if st else {})
        # CLI carries the all-time record for the headline side; ACIS supplies
        # the opposite-end record (e.g. coolest high on record).
        if record_side == 'right':
            r_right = rec if rec is not None else (st['vmax'] if st else None)
            r_right_y = rec_yrs if rec is not None else (st['vmax_years'] if st else [])
            r_left = st['vmin'] if st else None
            r_left_y = st['vmin_years'] if st else []
        else:
            r_left = rec if rec is not None else (st['vmin'] if st else None)
            r_left_y = rec_yrs if rec is not None else (st['vmin_years'] if st else [])
            r_right = st['vmax'] if st else None
            r_right_y = st['vmax_years'] if st else []
        _draw_gauge(ax, ob, ob_time, depart, center, sd, marks,
                    r_left, r_left_y, r_right, r_right_y)
        return center

    hi_avg = _gauge_for(ax_hi, high,
               _fmt_clock(props.get('high_time')), _num(props.get('high_depart')),
               hi_nml, _num(props.get('high_record')),
               props.get('high_record_years') or [], 'maxt', 'right')
    lo_avg = _gauge_for(ax_lo, low,
               _fmt_clock(props.get('low_time')), _num(props.get('low_depart')),
               lo_nml, _num(props.get('low_record')),
               props.get('low_record_years') or [], 'mint', 'left')

    # Panel plates: title left, headline climatology stat right (the
    # avg/daily-record readouts moved off the panels and onto these bars). The
    # two top plates share one baseline, hung a fixed gap below the header so
    # neither column can slide under the banner.
    plate_h = 0.040
    top_y = _header_bottom(fig) - 0.014 - plate_h
    _glass_plate(fig, 0.10, top_y, 0.30, plate_h, "High Temperature",
                 f"Avg: {hi_avg:.0f}°F" if hi_avg is not None else None)
    _glass_plate(fig, 0.10, 0.413, 0.30, plate_h, "Low Temperature",
                 f"Avg: {lo_avg:.0f}°F" if lo_avg is not None else None)

    # Precipitation (right column).
    rec, rec_y = props.get('precip_record'), props.get('precip_record_years')
    rec_s = ("Daily record: Missing" if rec in (None, 'M') else
             f"Daily record: {_fmt_in(rec)} ({_years_str(rec_y)})")
    _glass_plate(fig, 0.56, top_y, 0.41, plate_h, "Precipitation", rec_s)
    ax_p = fig.add_axes([0.56, 0.30, 0.41, 0.50])
    _draw_precip(ax_p, props)

    for i, line in enumerate(_misc_lines(props)):
        fig.text(0.765, 0.115 - 0.038 * i, line, fontsize=9.5, color='#CFD8DC',
                 ha='center', path_effects=_OUTLINE_DARK)

    # Legend + chrome.
    if clim is None:
        fig.text(0.01, 0.048, "σ bands estimated — no ACIS climatology for "
                 "this site (bands centered on the NWS normal, σ≈5°F)",
                 ha='left', va='bottom', fontsize=8, color='#FF8A65',
                 path_effects=_OUTLINE_FINE)
    fig.text(0.01, 0.008,
             "Gauge marks:  cyan = avg  ·  red = median  ·  white = 10th–"
             "90th %ile  ·  bands = ±1σ / ±2σ  ·  "
             "fill + yellow cursor = observed", ha='left', va='bottom',
             fontsize=8, color=TXT_DIM, path_effects=_OUTLINE_FINE)
    fig.text(0.99, 0.056, f"Based on text: {props.get('product', '?')}",
             ha='right', va='bottom', fontsize=7, color='#607D8B',
             path_effects=_OUTLINE_FINE)
    from datetime import timezone as _tz
    fig.text(0.99, 0.032, f"Generated {datetime.now(_tz.utc):%Y-%m-%d %H:%MZ}"
             "  ·  Data: NWS CLI via IEM  ·  Climatology: ACIS", ha='right',
             va='bottom', fontsize=7, color='#607D8B',
             path_effects=_OUTLINE_FINE)
    if wm is None:
        # Glass header carries the byline; only the fallback header needs one.
        fig.text(0.99, 0.008, "created by: Evan J. Lane", ha='right',
                 va='bottom', fontsize=8, color=TXT_DIM,
                 path_effects=_OUTLINE_FINE)

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    return fig


# ---------------------------------------------------------------------------
# Drivers
# ---------------------------------------------------------------------------
def _resolve_targets(args):
    state = args.state.upper()
    want = None
    if args.date:
        want = datetime.strptime(args.date, "%Y-%m-%d").date()
    day, props_by_sid = pick_report_day(state, want)
    if args.station:
        sid = args.station.upper()
        if sid not in props_by_sid:
            have = ", ".join(sorted(props_by_sid)) or "none"
            raise SystemExit(
                f"No CLI report for {sid} in {state} on {day} (have: {have})")
        props_by_sid = {sid: props_by_sid[sid]}
    if not props_by_sid:
        raise SystemExit(f"No CLI reports found for {state} on {day}.")
    return day, props_by_sid


def main(argv=None, keep_figs=False):
    ap = argparse.ArgumentParser(description="FrostByte daily climate report")
    ap.add_argument("--state", help="two-letter state/territory code, e.g. GA")
    ap.add_argument("--station", help="single CLI site id, e.g. KFTY")
    ap.add_argument("--date", help="report valid date YYYY-MM-DD "
                    "(default: latest complete)")
    ap.add_argument("--list", action="store_true",
                    help="print states + CLI site counts and exit")
    args = ap.parse_args(argv)

    if args.list:
        if fb_cli_stations is None:
            raise SystemExit("fb_cli_stations.py catalog missing")
        for st in sorted(fb_cli_stations.STATIONS):
            sites = fb_cli_stations.STATIONS[st]
            print(f"{st} ({fb_cli_stations.STATE_NAMES.get(st, st)}): "
                  f"{len(sites)} sites — "
                  + ", ".join(s[0] for s in sites))
        return []
    if not args.state:
        ap.error("--state is required (or --list)")

    day, props_by_sid = _resolve_targets(args)
    out_dir = fb_paths.output_dir("climate_report")
    figs = []
    n = len(props_by_sid)
    for i, (sid, props) in enumerate(sorted(props_by_sid.items()), 1):
        print(f"[{i}/{n}] {sid} — {props.get('name', '?')} …")
        try:
            fig = render_station(props, day)
        except Exception as e:
            print(f"[WARN] {sid} render failed: {e}")
            continue
        path = os.path.join(out_dir,
                            f"climate_{sid}_{day.strftime('%Y%m%d')}.png")
        fig.savefig(path, dpi=130, facecolor=fig.get_facecolor())
        print(f"✅ Saved: {path}")
        if keep_figs:
            figs.append(fig)
        else:
            plt.close(fig)
    return figs


def render_interactive(argv):
    """FrostByte interactive hook: same pipeline, returns live figures."""
    return main(argv, keep_figs=True)


def regen_station_catalog():
    """Rebuild fb_cli_stations.py from the live IEM feed (dev utility)."""
    day = _date.today() - timedelta(days=1)
    feats = fetch_cli_features(day)
    by_state = {}
    for p in feats.values():
        by_state.setdefault(p['state'], []).append(
            (p['station'], p['name'].replace('"', "'"), p['wfo']))
    try:
        names = dict(fb_cli_stations.STATE_NAMES)
    except Exception:
        names = {}
    lines = ['"""Auto-generated catalog of NWS CLI (daily CLImate report) '
             'sites — see climate_report.regen_station_catalog()."""', '',
             '# state -> [(station_id, site_name, wfo), ...] sorted by site name',
             'STATIONS = {']
    for st in sorted(by_state):
        lines.append(f'    "{st}": [')
        for sid, name, wfo in sorted(by_state[st], key=lambda t: t[1]):
            lines.append(f'        ("{sid}", "{name}", "{wfo}"),')
        lines.append('    ],')
    lines += ['}', '', 'STATE_NAMES = {']
    for st in sorted(by_state):
        lines.append(f'    "{st}": "{names.get(st, st)}",')
    lines += ['}', '']
    path = os.path.join(_fb_root, "fb_cli_stations.py")
    with open(path, "w") as f:
        f.write("\n".join(lines))
    print(f"Wrote {path}: {sum(len(v) for v in by_state.values())} sites")


if __name__ == "__main__":
    main()
