"""FrostByte — Climate & Teleconnections dashboard.

A different flavour of product from the rest of the suite: not a map of a moment,
but the state of the big slow modes that steer weeks-to-seasons of weather —
the MJO, ENSO, and the northern-annular / Pacific teleconnections. All driven by
pre-computed operational indices (no reanalysis/normals needed in-repo).

PRODUCTS:
  mjo             Madden-Julian Oscillation phase-space diagram (the iconic
                  Wheeler-Hendon plot) from NOAA's OMI index — trajectory of the
                  last ~60 days through the 8 phases.
  enso            ENSO monitor: recent Niño-3.4 SST anomaly + the ONI seasonal
                  history coloured El Niño / La Niña.
  teleconnections AO / NAO / PNA monthly index bars.

DATA (all live-verified 2026-07-22):
  * MJO  — NOAA PSL OMI (OLR MJO Index), psl.noaa.gov/mjo/mjoindex/omi.1x.txt.
    BoM's classic RMM file (rmm.74toRealtime.txt) went stale in Feb-2024, so OMI
    is the maintained realtime source. Columns: year month day [hour] PC1 PC2 amp
    — parsed from the END so both the 1x (no hour) and 4x variants work.
    Phase-space uses the documented OMI->RMM convention: RMM1 = OMI PC2,
    RMM2 = -OMI PC1 (psl.noaa.gov/mjo/mjoindex/).
  * ENSO — CPC ONI (data/indices/oni.ascii.txt) + Niño regions
    (ersst5.nino.mth.91-20.ascii).
  * Teleconnections — CPC monthly AO / NAO / PNA ascii.

USAGE:  python3 climate_indices.py <mjo|enso|teleconnections> [out.png] [--days 60]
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
import logging
import argparse
from datetime import datetime, timezone

import numpy as np
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patheffects as path_effects
from matplotlib.patches import Circle, FancyBboxPatch  # noqa: F401 (theme parity)

from forecast_meteogram import (
    GLASS_ACCENT, GLASS_FILL, FIG_BG_COLOR, TEXT_OUTLINE,
    draw_frostbyte_header, style_legend,
)
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

log = logging.getLogger("climate")
# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.output_dir()
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "climate")
except Exception:
    OUTPUT_DIR = os.path.join("output", "climate_indices")
    CACHE_DIR = os.path.join("cache", "climate")
_HDRS = {'User-Agent': 'FrostByte-Climate/1.0'}

OMI_URL = "https://psl.noaa.gov/mjo/mjoindex/omi.1x.txt"
ONI_URL = "https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt"
NINO_URL = "https://www.cpc.ncep.noaa.gov/data/indices/ersst5.nino.mth.91-20.ascii"
TELE_URL = {
    'AO':  "https://www.cpc.ncep.noaa.gov/products/precip/CWlink/daily_ao_index/monthly.ao.index.b50.current.ascii",
    'NAO': "https://www.cpc.ncep.noaa.gov/products/precip/CWlink/pna/norm.nao.monthly.b5001.current.ascii",
    'PNA': "https://www.cpc.ncep.noaa.gov/products/precip/CWlink/pna/norm.pna.monthly.b5001.current.ascii",
}

# ENSO event thresholds (°C anomaly) — CPC ONI convention.
ELNINO, LANINA = 0.5, -0.5
_MON_MID = 15   # plot monthly values mid-month


# ===========================================================================
# FETCH  (short text files; cached per-day so repeated runs are offline-fast)
# ===========================================================================
def _fetch_text(url, tag, max_age_h=6):
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache = os.path.join(CACHE_DIR, tag + ".txt")
    if os.path.exists(cache):
        age_h = (datetime.now().timestamp() - os.path.getmtime(cache)) / 3600
        if age_h < max_age_h:
            return open(cache, encoding='utf-8', errors='replace').read()
    try:
        r = requests.get(url, headers=_HDRS, timeout=40)
        r.raise_for_status()
        with open(cache, 'w', encoding='utf-8') as f:
            f.write(r.text)
        return r.text
    except Exception as e:                                     # noqa: BLE001
        if os.path.exists(cache):
            log.warning("%s fetch failed (%s); using stale cache.", tag, type(e).__name__)
            return open(cache, encoding='utf-8', errors='replace').read()
        raise


def fetch_omi(days=60):
    """OMI trajectory: last `days` daily records as (dates, rmm1, rmm2, amp).
    Columns are parsed from the END of each line so the 1x (yr mon day PC1 PC2
    amp) and 4x (…hour PC1 PC2 amp) layouts both work. Applies the OMI->RMM
    convention: RMM1 = PC2, RMM2 = -PC1."""
    txt = _fetch_text(OMI_URL, "omi")
    recs = []
    for line in txt.splitlines():
        p = line.split()
        if len(p) < 6:
            continue
        try:
            y, m, d = int(p[0]), int(p[1]), int(p[2])
            pc1, pc2, amp = float(p[-3]), float(p[-2]), float(p[-1])
        except ValueError:
            continue                      # header / comment line
        if abs(pc1) > 1e30 or abs(pc2) > 1e30:
            continue                      # missing-value sentinel
        recs.append((datetime(y, m, d), pc2, -pc1, amp))    # -> RMM1, RMM2, amp
    recs = recs[-days:]
    dates = [r[0] for r in recs]
    return (dates, np.array([r[1] for r in recs]),
            np.array([r[2] for r in recs]), np.array([r[3] for r in recs]))


def fetch_oni():
    """ONI seasonal anomalies as (labels, mid_dates, anom). Season label is the
    3-month code (DJF...); mid-month date is the centre month for plotting."""
    txt = _fetch_text(ONI_URL, "oni")
    seas_mid = {"DJF": 1, "JFM": 2, "FMA": 3, "MAM": 4, "AMJ": 5, "MJJ": 6,
                "JJA": 7, "JAS": 8, "ASO": 9, "SON": 10, "OND": 11, "NDJ": 12}
    labels, dates, anom = [], [], []
    for line in txt.splitlines():
        p = line.split()
        if len(p) < 4 or p[0] == "SEAS":
            continue
        try:
            seas, yr, an = p[0], int(p[1]), float(p[3])
        except (ValueError, IndexError):
            continue
        labels.append(f"{seas} {yr}")
        dates.append(datetime(yr, seas_mid.get(seas, 6), _MON_MID))
        anom.append(an)
    return labels, dates, np.array(anom)


def fetch_nino34():
    """Niño-3.4 monthly SST anomaly as (dates, anom). The file has 10 columns;
    Niño-3.4 anomaly is the last one."""
    txt = _fetch_text(NINO_URL, "nino")
    dates, anom = [], []
    for line in txt.splitlines():
        p = line.split()
        if len(p) < 10 or not p[0].isdigit():
            continue
        try:
            yr, mon, n34a = int(p[0]), int(p[1]), float(p[9])
        except ValueError:
            continue
        dates.append(datetime(yr, mon, _MON_MID))
        anom.append(n34a)
    return dates, np.array(anom)


def fetch_teleconnection(name):
    """CPC monthly index (AO/NAO/PNA) as (dates, values). Lines are 'YYYY M val'."""
    txt = _fetch_text(TELE_URL[name], name.lower())
    dates, vals = [], []
    for line in txt.splitlines():
        p = line.split()
        if len(p) < 3:
            continue
        try:
            yr, mon, v = int(p[0]), int(p[1]), float(p[2])
        except ValueError:
            continue
        dates.append(datetime(yr, mon, _MON_MID))
        vals.append(v)
    return dates, np.array(vals)


# ===========================================================================
# SHARED STYLING
# ===========================================================================
def _style_ax(ax):
    ax.set_facecolor('#20262F')
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT)
    ax.tick_params(colors='white', labelsize=9)
    ax.grid(True, color='#3A4450', linewidth=0.6, alpha=0.7)


# Thin black stroke wrapped around the axis tick numbers so they stay crisp over
# the dark panel + gridlines (lighter than the full TEXT_OUTLINE used on labels).
_TICK_OUTLINE = [path_effects.withStroke(linewidth=1.8, foreground='black'),
                 path_effects.Normal()]


def _outline_ticks(fig, *axes):
    """Wrap every x/y tick number in a thin black outline. Forces a draw first so
    the date-formatter tick labels exist and their Text artists (reused on the
    savefig redraw) keep the path effect."""
    fig.canvas.draw()
    for ax in axes:
        for lbl in ax.get_xticklabels() + ax.get_yticklabels():
            lbl.set_path_effects(_TICK_OUTLINE)


def _save(fig, product, output):
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    now = datetime.now(timezone.utc)
    if output is None:
        output = os.path.join(OUTPUT_DIR, f"climate_{product}.png")
    base, ext = os.path.splitext(output)
    final = f"{base}_{now:%Y_%m_%d_%H%MZ}{ext or '.png'}"
    plt.savefig(final, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


# ===========================================================================
# MJO PHASE DIAGRAM
# ===========================================================================
# Octant centre angle (deg) -> geographic label groups. With RMM1=x, RMM2=y:
#   phases 2,3 bottom = Indian Ocean; 4,5 right = Maritime Continent;
#   6,7 top = Western Pacific; 8,1 left = Western Hemisphere & Africa.
def _mjo_phase(rmm1, rmm2):
    theta = np.degrees(np.arctan2(rmm2, rmm1)) % 360.0
    return int(((theta // 45) + 4) % 8) + 1


def render_mjo(days=60, output=None):
    dates, rmm1, rmm2, amp = fetch_omi(days)
    if len(dates) < 2:
        raise RuntimeError("OMI trajectory too short.")
    lim = max(3.0, float(np.nanmax(np.hypot(rmm1, rmm2))) * 1.15)

    fig = plt.figure(figsize=(13, 13.5), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.12, 0.075, 0.76, 0.80])
    _style_ax(ax)
    ax.set_xlim(-lim, lim)
    ax.set_ylim(-lim, lim)
    ax.set_aspect('equal')

    # Octant dividers (x=0, y=0, y=±x) + the unit "weak MJO" circle.
    for a, b in [((-lim, lim), (0, 0)), ((0, 0), (-lim, lim)),
                 ((-lim, lim), (-lim, lim)), ((-lim, lim), (lim, -lim))]:
        ax.plot(a, b, color='#3A4450', linewidth=0.9, zorder=1)
    ax.add_patch(Circle((0, 0), 1.0, fill=True, facecolor='#2b323c',
                        edgecolor='#5a6675', linewidth=1.0, zorder=1.2))
    ax.text(0, 0, 'weak\nMJO', color='#9AA0A6', ha='center', va='center',
            fontsize=9, zorder=1.3)

    # Phase numbers at octant centres, r≈0.9*lim.
    centres = {1: 202.5, 2: 247.5, 3: 292.5, 4: 337.5,
               5: 22.5, 6: 67.5, 7: 112.5, 8: 157.5}
    for ph, ang in centres.items():
        r = 0.92 * lim
        ax.text(r * np.cos(np.radians(ang)), r * np.sin(np.radians(ang)),
                str(ph), color='#7f8a99', fontsize=20, fontweight='bold',
                ha='center', va='center', zorder=1.4)

    # Geographic labels OUTSIDE the frame on each side (clip_on=False) so they
    # never collide with the trajectory or axis identity.
    ax.text(0, -1.07 * lim, 'Indian Ocean', color=GLASS_ACCENT, fontsize=13,
            fontweight='bold', ha='center', va='top', clip_on=False,
            path_effects=TEXT_OUTLINE)
    ax.text(1.075 * lim, 0, 'Maritime Continent', color=GLASS_ACCENT, fontsize=13,
            fontweight='bold', ha='center', va='bottom', rotation=-90,
            clip_on=False, path_effects=TEXT_OUTLINE)
    ax.text(0, 1.07 * lim, 'Western Pacific', color=GLASS_ACCENT, fontsize=13,
            fontweight='bold', ha='center', va='bottom', clip_on=False,
            path_effects=TEXT_OUTLINE)
    ax.text(-1.075 * lim, 0, 'Western Hem. & Africa', color=GLASS_ACCENT,
            fontsize=13, fontweight='bold', ha='center', va='bottom', rotation=90,
            clip_on=False, path_effects=TEXT_OUTLINE)
    # Axis identity as a quiet footnote (the geo labels + phase numbers lead).
    fig.text(0.88, 0.045, 'x = RMM1 (OMI PC2)   ·   y = RMM2 (−OMI PC1)',
             color='#9AA0A6', fontsize=9, ha='right', va='center')

    # Trajectory, coloured by recency (older = dim, recent = bright cyan).
    n = len(dates)
    cmap = plt.cm.cool
    for i in range(1, n):
        ax.plot(rmm1[i-1:i+1], rmm2[i-1:i+1], color=cmap(i / n), linewidth=1.8,
                alpha=0.85, zorder=3, solid_capstyle='round')
    ax.scatter(rmm1, rmm2, c=np.arange(n), cmap=cmap, s=22, zorder=4,
               edgecolors='none')
    # Endpoints: first (hollow) and last (big, labelled with date + phase).
    ax.scatter([rmm1[0]], [rmm2[0]], s=70, facecolors='none',
               edgecolors='white', linewidths=1.4, zorder=5)
    ax.scatter([rmm1[-1]], [rmm2[-1]], s=160, color='white', zorder=6,
               edgecolors=GLASS_ACCENT, linewidths=2.0)
    ph_now = _mjo_phase(rmm1[-1], rmm2[-1])
    ax.annotate(f"{dates[-1]:%b %d}\nPhase {ph_now}  ·  amp {amp[-1]:.2f}",
                (rmm1[-1], rmm2[-1]), textcoords="offset points", xytext=(12, 8),
                color='white', fontsize=11, fontweight='bold',
                path_effects=TEXT_OUTLINE, zorder=7)

    strength = ("strong" if amp[-1] >= 1.5 else "moderate" if amp[-1] >= 1.0
                else "weak / incoherent")
    title = (f"Madden-Julian Oscillation — OMI Phase Diagram   ·   "
             f"last {n} days to {dates[-1]:%Y-%m-%d}   ·   {strength}")
    draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.945,
                          badge_size=0.062, badge_align='center')
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)   # busy phase diagram → margins only
    return _save(fig, "mjo", output)


# ===========================================================================
# ENSO MONITOR
# ===========================================================================
def render_enso(years=6, output=None):
    ndates, nanom = fetch_nino34()
    olabels, odates, oanom = fetch_oni()

    fig = plt.figure(figsize=(16, 11), facecolor=FIG_BG_COLOR)
    gs_ = fig.add_gridspec(2, 1, height_ratios=[1, 1], hspace=0.28,
                           left=0.07, right=0.965, top=0.90, bottom=0.08)

    # --- Panel A: recent Niño-3.4 monthly anomaly ---
    axa = fig.add_subplot(gs_[0]); _style_ax(axa)
    cut = datetime(datetime.now().year - years, 1, 1)
    idx = [i for i, d in enumerate(ndates) if d >= cut]
    dd = [ndates[i] for i in idx]
    aa = nanom[idx]
    axa.axhline(0, color='#8a93a0', lw=0.8)
    axa.axhline(ELNINO, color='#ff6b6b', lw=0.8, ls='--', alpha=0.6)
    axa.axhline(LANINA, color='#5b8def', lw=0.8, ls='--', alpha=0.6)
    axa.plot(dd, aa, color='white', lw=2.0, zorder=4, path_effects=TEXT_OUTLINE)
    axa.fill_between(dd, aa, ELNINO, where=(aa >= ELNINO), interpolate=True,
                     color='#ff6b6b', alpha=0.55, zorder=3)
    axa.fill_between(dd, aa, LANINA, where=(aa <= LANINA), interpolate=True,
                     color='#5b8def', alpha=0.55, zorder=3)
    axa.set_ylabel('Niño-3.4 SST anomaly (°C)', color=GLASS_ACCENT, fontsize=11,
                   fontweight='bold', path_effects=TEXT_OUTLINE)
    axa.set_title(f"Latest: {aa[-1]:+.2f} °C  ({dd[-1]:%b %Y})", color=GLASS_ACCENT,
                  fontsize=12, fontweight='bold', loc='left', path_effects=TEXT_OUTLINE)
    axa.xaxis.set_major_locator(mdates.YearLocator())
    axa.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))

    # --- Panel B: ONI seasonal history bars ---
    axb = fig.add_subplot(gs_[1]); _style_ax(axb)
    oidx = [i for i, d in enumerate(odates) if d >= datetime(datetime.now().year - 12, 1, 1)]
    od = [odates[i] for i in oidx]
    ov = oanom[oidx]
    colors = np.where(ov >= ELNINO, '#ff6b6b',
                      np.where(ov <= LANINA, '#5b8def', '#8a93a0'))
    axb.bar(od, ov, width=28, color=colors, edgecolor='none', zorder=3)
    axb.axhline(ELNINO, color='#ff6b6b', lw=0.8, ls='--', alpha=0.6)
    axb.axhline(LANINA, color='#5b8def', lw=0.8, ls='--', alpha=0.6)
    axb.axhline(0, color='#8a93a0', lw=0.8)
    axb.set_ylabel('ONI (3-mo Niño-3.4 anomaly, °C)', color=GLASS_ACCENT, fontsize=11,
                   fontweight='bold', path_effects=TEXT_OUTLINE)
    axb.text(0.995, 0.93, 'red = El Niño (≥+0.5)   ·   blue = La Niña (≤−0.5)',
             transform=axb.transAxes, ha='right', va='top', color='#9AA0A6', fontsize=9)
    axb.xaxis.set_major_locator(mdates.YearLocator())
    axb.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))

    title = (f"ENSO Monitor — Niño-3.4 SST anomaly & Oceanic Niño Index   ·   "
             f"through {olabels[-1] if olabels else '—'}")
    draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.945,
                          badge_size=0.062, badge_align='center')
    _outline_ticks(fig, axa, axb)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=[axa, axb])
    return _save(fig, "enso", output)


# ===========================================================================
# TELECONNECTION INDICES
# ===========================================================================
def render_teleconnections(years=5, output=None):
    fig = plt.figure(figsize=(16, 12), facecolor=FIG_BG_COLOR)
    names = ['AO', 'NAO', 'PNA']
    long = {'AO': 'Arctic Oscillation', 'NAO': 'North Atlantic Oscillation',
            'PNA': 'Pacific–North American'}
    gs_ = fig.add_gridspec(3, 1, hspace=0.22, left=0.07, right=0.965,
                           top=0.90, bottom=0.06)
    cut = datetime(datetime.now().year - years, 1, 1)
    latest = {}
    axes = []
    for i, nm in enumerate(names):
        ax = fig.add_subplot(gs_[i]); _style_ax(ax); axes.append(ax)
        dates, vals = fetch_teleconnection(nm)
        idx = [k for k, d in enumerate(dates) if d >= cut]
        dd = [dates[k] for k in idx]
        vv = vals[idx]
        latest[nm] = (dd[-1], vv[-1]) if len(vv) else (None, np.nan)
        colors = np.where(vv >= 0, '#ff8c5a', '#5b8def')
        ax.bar(dd, vv, width=26, color=colors, edgecolor='none', zorder=3)
        ax.axhline(0, color='#8a93a0', lw=0.8)
        ax.set_ylabel(f"{nm} index", color=GLASS_ACCENT, fontsize=11,
                      fontweight='bold', path_effects=TEXT_OUTLINE)
        ax.set_title(f"{long[nm]}   ·   latest {vv[-1]:+.2f} ({dd[-1]:%b %Y})"
                     if len(vv) else long[nm], color=GLASS_ACCENT, fontsize=11,
                     fontweight='bold', loc='left', path_effects=TEXT_OUTLINE)
        ax.xaxis.set_major_locator(mdates.YearLocator())
        ax.xaxis.set_major_formatter(mdates.DateFormatter('%Y'))

    title = "Northern-Hemisphere Teleconnections — AO · NAO · PNA (monthly)"
    draw_frostbyte_header(fig, title, x0=0.05, x1=0.95, band_bottom=0.945,
                          badge_size=0.062, badge_align='center')
    _outline_ticks(fig, *axes)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=axes)
    return _save(fig, "teleconnections", output)


_PRODUCTS = {
    'mjo': render_mjo, 'enso': render_enso, 'teleconnections': render_teleconnections,
}


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte climate & teleconnections dashboard.")
    p.add_argument('product', choices=list(_PRODUCTS))
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--days', type=int, default=60, help="MJO trajectory length (days)")
    args = p.parse_args(argv)
    if args.product == 'mjo':
        render_mjo(days=args.days, output=args.output)
    else:
        _PRODUCTS[args.product](output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
