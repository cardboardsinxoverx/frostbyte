#!/usr/bin/env python3
"""
tc_ace.py -- FrostByte cumulative ACE (Accumulated Cyclone Energy) analysis charts

Two products, both drawn in the Model Intensity Guidance chart family (charcoal
panel, cyan glass frame, black-core lines, broadcast banner):

  season <BASIN>   Season-to-date cumulative ACE for a basin (AL EP CP WP IO SH,
                   aliases atl/epac/cpac/wpac/nio/shem accepted). One running-ACE
                   line per numbered storm plus the bold white basin total.
  storm <ID>       Single-storm chart: best-track intensity over the Saffir-Simpson
                   bands with the storm's cumulative ACE on a twin axis.

ACE = sum of vmax^2 / 10^4 over synoptic-hour (00/06/12/18Z) BEST fixes at
tropical-storm strength or greater. Where the deck carries meaningful storm
types (NHC basins) only tropical/subtropical states count (TS/SS/HU/TY/ST);
JTWC decks leave the type column as 'XX', so those basins gate on vmax alone.
B-deck wind-radii repeats (one line per 34/50/64-kt threshold) are deduped to
the first line per DTG -- counting them all would triple the ACE.

Data (all public, no auth):
  - NHC best tracks:      https://ftp.nhc.noaa.gov/atcf/btk/           (AL/EP/CP)
  - RAL/TCGP open decks:  https://hurricanes.ral.ucar.edu/repository/data/bdecks_open/<year>/
                          (all basins; also the season roster via the autoindex)
  - Local backstop:       data/verify/bdeck/<SID>/b<sid>.latest.dat (fbyt_verify bank)
Fetched decks are merged into a per-storm JSON cache so history survives a
truncated or rotated upstream file (same policy as tc_diagnostics.py).

Interpreter: ./.venv-1/bin/python3
Author: Evan J. Lane / FrostByte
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
import fb_paths
import fb_banner        # broadcast banner (shared house header)
# --- end FrostByte paths ---

import argparse
import json
import logging
import math
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import matplotlib
matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.patheffects as pe
import matplotlib.pyplot as plt
import numpy as np
import requests
import urllib3
from urllib3.exceptions import InsecureRequestWarning

urllib3.disable_warnings(InsecureRequestWarning)

UTC = timezone.utc
UA = {"User-Agent": "Mozilla/5.0 FrostByte/1.0"}
RAL = "hurricanes.ral.ucar.edu/repository/data/bdecks_open"
NHC_BTK = "https://ftp.nhc.noaa.gov/atcf/btk"

# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)
CACHE_DIR = fb_paths.CACHE_DIR
VERIFY_DIR = os.environ.get("FROSTBYTE_VERIFY_DIR") or os.path.join(fb_paths.DATA_DIR, "verify")

# ----------------------------- house theme ---------------------------------
FIG_BG_COLOR = "#333333"
AXES_BG_COLOR = "#2B2B2B"
GLASS_ACCENT = "#00BFFF"
GLASS_FILL = "#222A35"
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
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None

# Distinct hues from the intensity chart's main-model table, ordered for contrast
# on the dark panel; cycled when a season has more storms than entries.
STORM_PALETTE = [
    "#3B82F6", "#FF3B30", "#FFD400", "#2DD4BF", "#FF3EA5", "#8B5CF6",
    "#FF7A00", "#22D3EE", "#9AE600", "#F97316", "#C4B5FD", "#FF6EC7",
    "#5AA9F0", "#00C2A8", "#FFB000", "#B49CFF", "#E8873A", "#2ECC40",
    "#93C5FD", "#FFB3C6", "#DA70D6", "#FFE14D",
]

# Saffir-Simpson bands, exactly as the intensity guidance chart draws them.
SS_BANDS = [
    ("Cat 5", 137, 10000, "#FF00FF"),
    ("Cat 4", 113, 136, "#DA70D6"),
    ("Cat 3", 96, 112, "#FF4500"),
    ("Cat 2", 83, 95, "#FFA500"),
    ("Cat 1", 64, 82, "#FFD700"),
    ("TS", 34, 63, "#00FA9A"),
]

BASINS = ("AL", "EP", "CP", "WP", "IO", "SH")
BASIN_ALIASES = {
    "AL": "AL", "ATL": "AL", "ATLANTIC": "AL",
    "EP": "EP", "EPAC": "EP", "EASTPAC": "EP",
    "CP": "CP", "CPAC": "CP",
    "WP": "WP", "WPAC": "WP", "WESTPAC": "WP",
    "IO": "IO", "NIO": "IO", "NINDIAN": "IO",
    "SH": "SH", "SHEM": "SH",
}
BASIN_LONG = {
    "AL": "North Atlantic", "EP": "Eastern North Pacific",
    "CP": "Central North Pacific", "WP": "Western North Pacific",
    "IO": "North Indian Ocean", "SH": "Southern Hemisphere",
}
_BASIN_LETTER_TO_ATCF = {"W": "WP", "L": "AL", "E": "EP", "C": "CP",
                         "A": "IO", "B": "IO", "S": "SH", "P": "SH"}

# States that count toward ACE when the agency fills the type column in
# (NHC/CPHC). TD is sub-34 kt by definition so listing it changes nothing,
# but EX/LO/DB fixes at gale force are deliberately excluded -- ACE is a
# tropical/subtropical metric. JTWC decks carry 'XX' for every row, so a
# deck with no meaningful state anywhere falls back to the vmax gate alone.
ACE_STATES = {"TS", "SS", "HU", "TY", "ST"}
KNOWN_STATES = {"TD", "TS", "HU", "TY", "ST", "SS", "EX", "SD",
                "LO", "WV", "DB", "MD", "IN", "DS", "ET", "PT"}


def _dbg(msg):
    print(f"[tcace] {msg}", file=sys.stderr, flush=True)


def _season_year(basin, now=None):
    """Default season year for a basin. SH ids carry the Jul-Jun SEASON year,
    so from July 1 the current SH season is calendar year + 1 -- the same
    rule the GUI applies when it completes a bare storm id."""
    now = now or datetime.now(UTC)
    return str(now.year + 1) if basin == "SH" and now.month >= 7 else str(now.year)


def _progress(frac, msg):
    print(f"PROGRESS {min(max(frac, 0.0), 1.0):.2f} {msg}", flush=True)


# ----------------------------- fetch + parse --------------------------------

def _get(url, timeout=20, html_ok=False):
    try:
        r = requests.get(url, headers=UA, verify=False, timeout=timeout)
        if r.status_code != 200:
            return None
        text = r.text
        if not html_ok and "<html" in text[:200].lower():
            return None
        return text
    except Exception:
        return None


def parse_bdeck(text):
    """ATCF b-deck text -> ({datetime: {vmax, mslp, state}}, name).

    Keeps only BEST lines, first line per DTG (wind-radii repeats dropped).
    vmax/mslp <= 0 become NaN; state is the raw development-level column.
    """
    rows, name = {}, None
    for ln in (text or "").splitlines():
        p = [s.strip() for s in ln.split(",")]
        if len(p) < 11 or p[4] != "BEST":
            continue
        try:
            t = datetime.strptime(p[2][:10], "%Y%m%d%H").replace(tzinfo=UTC)
        except ValueError:
            continue
        if t in rows:
            continue
        def _num(s):
            try:
                v = float(s)
            except (TypeError, ValueError):
                return float("nan")
            return v if v > 0 else float("nan")
        state = p[10].upper() if len(p) > 10 else ""
        # Last valid name wins: early fixes carry TWELVE-style placeholders,
        # the assigned name appears once the system is named. INVEST and NHC's
        # GENESIS### pre-designation tags are not names.
        if len(p) > 27 and p[27]:
            cand = p[27].upper()
            if not cand.isdigit() and cand != "INVEST" \
                    and not cand.startswith("GENESIS"):
                name = cand
        rows[t] = {"vmax": _num(p[8]), "mslp": _num(p[9]), "state": state}
    return rows, name


def _verify_bank_text(sid):
    path = os.path.join(VERIFY_DIR, "bdeck", sid, f"b{sid.lower()}.latest.dat")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _bdeck_urls(basin, num, year):
    b = basin.lower()
    urls = []
    if basin in ("AL", "EP", "CP"):
        urls.append(f"{NHC_BTK}/b{b}{num}{year}.dat")
    for scheme in ("https", "http"):
        urls.append(f"{scheme}://{RAL}/{year}/b{b}{num}{year}.dat")
    if basin == "SH":
        # SH ids carry the SEASON year (Jul-Jun); RAL files by calendar year,
        # so the deck may sit in the previous calendar directory.
        for scheme in ("https", "http"):
            urls.append(f"{scheme}://{RAL}/{int(year) - 1}/b{b}{num}{year}.dat")
    urls.append(f"http://{RAL}/b{b}{num}{year}.dat")
    return urls


def _union_rows(base, new):
    """Merge fix maps; new wins per fix, but finite/typed base fields survive."""
    out = dict(base)
    for t, r in new.items():
        old = out.get(t)
        if old is None:
            out[t] = dict(r)
            continue
        merged = dict(old)
        for k in ("vmax", "mslp"):
            v = r.get(k, float("nan"))
            if isinstance(v, float) and math.isfinite(v):
                merged[k] = v
        if r.get("state") and r["state"] != "XX":
            merged["state"] = r["state"]
        elif not merged.get("state"):
            merged["state"] = r.get("state", "")
        out[t] = merged
    return out


def _cache_path(sid):
    return os.path.join(CACHE_DIR, f"tcace_bdeck_{sid}.json")


def _load_cache(sid):
    try:
        with open(_cache_path(sid), "r", encoding="utf-8") as f:
            blob = json.load(f)
        rows = {}
        for r in blob.get("rows", []):
            t = datetime.strptime(r["t"], "%Y%m%d%H").replace(tzinfo=UTC)
            rows[t] = {"vmax": r.get("vmax") if r.get("vmax") is not None else float("nan"),
                       "mslp": r.get("mslp") if r.get("mslp") is not None else float("nan"),
                       "state": r.get("state") or ""}
        return rows, blob.get("name")
    except Exception:
        return {}, None


def _save_cache(sid, rows, name):
    def _jnum(v):
        return v if isinstance(v, float) and math.isfinite(v) else None
    blob = {"name": name,
            "rows": [{"t": t.strftime("%Y%m%d%H"), "vmax": _jnum(r["vmax"]),
                      "mslp": _jnum(r["mslp"]), "state": r["state"]}
                     for t, r in sorted(rows.items())]}
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(_cache_path(sid), "w", encoding="utf-8") as f:
            json.dump(blob, f)
    except OSError:
        pass


# RAL routinely collapses fresh WP/IO decks to a lone TCVitals line; a source
# below this many fixes keeps the mirror walk going so the next one can fill in.
_THIN_BDECK = 3


def fetch_bdeck(basin, num, year):
    """Best-track fixes for one storm: verify bank <- live deck, merged with
    the on-disk cache so history survives a truncated upstream file.

    Returns (rows dict, name or None). Empty dict when nothing anywhere.
    """
    sid = f"{basin}{num}{year}"
    rows, name = {}, None
    bank = _verify_bank_text(sid)
    if bank:
        rows, name = parse_bdeck(bank)
    live, live_name = {}, None
    for url in _bdeck_urls(basin, num, year):
        text = _get(url)
        if not (text and text.count(",") > 10):
            continue
        parsed, pname = parse_bdeck(text)
        if not parsed:
            continue
        live = _union_rows(live, parsed)
        live_name = pname or live_name
        if len(live) >= _THIN_BDECK:
            break
    if live:
        rows = _union_rows(rows, live)
        name = live_name or name
    cached, cached_name = _load_cache(sid)
    if cached:
        rows = _union_rows(cached, rows)
        name = name or cached_name
    if rows:
        _save_cache(sid, rows, name)
    return rows, name


def season_roster(basin, year):
    """Numbered storm ids for a basin-year from the RAL open-deck autoindex,
    with gap-filling: a missing number below the season max means a storm
    existed but the mirror lost its deck -- still worth a fetch attempt.
    """
    pat = re.compile(r"b(%s)(\d{2})(%s)\.dat" % (basin.lower(), re.escape(year)), re.I)
    nums = set()
    index_ok = False
    ydirs = [year] if basin != "SH" else [year, str(int(year) - 1)]
    for ydir in ydirs:
        for scheme in ("https", "http"):
            html = _get(f"{scheme}://{RAL}/{ydir}/", html_ok=True)
            if html:
                index_ok = True
                nums |= {int(m.group(2)) for m in pat.finditer(html)}
                break
    numbered = {n for n in nums if 0 < n < 50}
    gaps = set(range(1, max(numbered) + 1)) - numbered if numbered else set()
    # The local caches may know storms the mirror has since dropped.
    for src in (CACHE_DIR, os.path.join(VERIFY_DIR, "bdeck")):
        try:
            for entry in os.listdir(src):
                m = re.search(r"(%s)(\d{2})(%s)" % (basin, year), entry)
                if m and 0 < int(m.group(2)) < 50:
                    numbered.add(int(m.group(2)))
        except OSError:
            pass
    return sorted(numbered), sorted(gaps - numbered), index_ok


# ----------------------------- ACE math -------------------------------------

def ace_fixes(rows):
    """Sorted per-fix ACE records: (t, vmax, counts, d_ace).

    A fix counts when it is on a synoptic hour, vmax >= 34 kt, and its state
    allows it. The state gate is PER FIX: a fix carrying a meaningful
    development level (NHC/CPHC decks) must be tropical/subtropical; a fix
    typed 'XX' or blank (JTWC decks, TCVitals-derived mirror copies) has no
    opinion and gates on vmax alone. Merged decks can mix typed and untyped
    sources, so a whole-deck rule would silently zero the untyped fixes.
    """
    out = []
    for t, r in sorted(rows.items()):
        v = r["vmax"]
        state_ok = (r["state"] in ACE_STATES) if r["state"] in KNOWN_STATES else True
        ok = (t.hour in (0, 6, 12, 18) and isinstance(v, float)
              and math.isfinite(v) and v >= 34.0 and state_ok)
        out.append((t, v, ok, (v * v) / 1e4 if ok else 0.0))
    return out


def cum_series(fixes):
    """(times, running ACE) for steps-post plotting; jump lands on its fix."""
    if not fixes:
        return [], []
    ts = [fixes[0][0]]
    ys = [0.0]
    run = 0.0
    for t, _v, _ok, da in fixes:
        run += da
        ts.append(t)
        ys.append(run)
    return ts, ys


# ----------------------------- chart furniture ------------------------------

def _apply_header(fig, title):
    try:
        if fb_banner.banner_enabled():
            fb_banner.draw_top_banner(fig, title)
            return
    except Exception:
        pass
    fig.suptitle(title, color="white", weight="bold", fontsize=15)


def _style_axes(ax):
    ax.set_facecolor(AXES_BG_COLOR)
    for sp in ax.spines.values():
        sp.set_color(GLASS_ACCENT)
        sp.set_linewidth(2.0)
    ax.tick_params(axis="both", colors="white")
    ax.grid(True, linestyle="--", color="gray", alpha=0.4)


def _zulu_date_axis(ax, fmt="%b-%d", maxticks=12):
    ax.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=maxticks))
    ax.xaxis.set_major_formatter(mdates.DateFormatter(fmt))
    for lab in ax.get_xticklabels():
        lab.set_rotation(30)
        lab.set_ha("right")
        lab.set_rotation_mode("anchor")


def _outline_ticks(*axes):
    for ax in axes:
        for lab in ax.get_xticklabels() + ax.get_yticklabels():
            lab.set_path_effects(TEXT_OUTLINE)
        ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
        ax.yaxis.label.set_path_effects(TEXT_OUTLINE)


def _bottom_glass_legend(fig, ax, handles, labels, colors):
    """Full-width glass legend under the axes, house rules: the widest ncol
    whose natural width fits the axes, expanded edge-to-edge, with its top
    anchored a few pixels below the lowest x-tick/xlabel pixel."""
    kw = dict(facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT, fontsize=6.5,
              fancybox=True, columnspacing=1.0, handlelength=1.3,
              handletextpad=0.4, labelspacing=0.35, framealpha=0.9)
    fit = 1
    for ncol in (5, 4, 3, 2, 1):
        leg = ax.legend(handles, labels, ncol=ncol, loc="lower left", **kw)
        fig.canvas.draw()
        ok = leg.get_window_extent().width <= ax.get_window_extent().width
        leg.remove()
        if ok or ncol == 1:
            fit = ncol
            break
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    low_px = ax.get_window_extent().y0
    for artist in list(ax.get_xticklabels()) + [ax.xaxis.label]:
        try:
            if artist.get_text():
                low_px = min(low_px, artist.get_window_extent(renderer).y0)
        except Exception:
            pass
    top_frac = ax.transAxes.inverted().transform((0, low_px - 6))[1]
    leg = ax.legend(handles, labels, ncol=fit, loc="upper left",
                    bbox_to_anchor=(0.0, top_frac - 0.12, 1.0, 0.12),
                    mode="expand", borderaxespad=0.0, **kw)
    leg.get_frame().set_linewidth(2.0)
    for txt, c in zip(leg.get_texts(), colors):
        txt.set_color(c)
        txt.set_path_effects(TEXT_OUTLINE)
    leg.set_zorder(1000)
    return leg


def _credit(fig, ax, leg=None):
    """Data credit in the figure margin, out of the data panel: right-aligned
    just below the legend strip (or below the axes when there is no legend)."""
    text = "Best-track data: NOAA/NHC · UCAR/RAL TCGP"
    y = None
    if leg is not None:
        try:
            fig.canvas.draw()
            bb = leg.get_window_extent()
            y = fig.transFigure.inverted().transform((0, bb.y0 - 6))[1]
        except Exception:
            y = None
    if y is None:
        y = max(ax.get_position().y0 - 0.115, 0.005)
    fig.text(ax.get_position().x1, y, text, ha="right", va="top", fontsize=7,
             color=BYLINE_GRAY, path_effects=TEXT_OUTLINE, zorder=12)


def _save(fig, ax, out_path):
    if draw_map_watermark:
        draw_map_watermark(ax)   # FrostByte emblem, bottom-left inside the panel
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    fig.savefig(out_path, bbox_inches="tight", pad_inches=0, dpi=220,
                facecolor=fig.get_facecolor())
    plt.close(fig)


# ----------------------------- season chart ---------------------------------

def _plot_empty_season(basin, year, out_path):
    """Season chart with no numbered systems yet -- an honest zero, not a crash."""
    fig = plt.figure(figsize=(12, 9), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.32, 0.88, 0.56])
    _style_axes(ax)
    start_year = int(year) - 1 if basin == "SH" else int(year)
    start_month = 7 if basin == "SH" else 1
    start = datetime(start_year, start_month, 1, tzinfo=UTC)
    season_end = (datetime(int(year), 6, 30, tzinfo=UTC) if basin == "SH"
                  else datetime(int(year), 12, 31, tzinfo=UTC))
    end = min(datetime.now(UTC), season_end)
    if end <= start:
        end = season_end
    ax.set_xlim(start, end)
    ax.set_ylim(0, 10)
    ax.set_xlabel("Date (UTC)", fontsize=12, color=GLASS_ACCENT, fontweight="bold")
    ax.set_ylabel("Cumulative ACE ($10^4$ kt$^2$)", fontsize=12,
                  color=GLASS_ACCENT, fontweight="bold")
    _zulu_date_axis(ax)
    ax.text(0.5, 0.55, "No numbered tropical cyclones on record this season",
            transform=ax.transAxes, ha="center", color="white", fontsize=15,
            fontweight="bold", path_effects=TEXT_OUTLINE)
    ax.text(0.5, 0.47, f"Season ACE 0.0 through {end:%b %d %Y}",
            transform=ax.transAxes, ha="center", color="#D9D9D9", fontsize=10,
            path_effects=TEXT_OUTLINE)
    _outline_ticks(ax)
    _credit(fig, ax)
    _apply_header(fig, f"{year} {BASIN_LONG[basin]} Cumulative ACE")
    _save(fig, ax, out_path)
    print(f"Success: season ACE {basin} {year} (0 storms, total 0.0) -> {out_path}")
    return True


def plot_season(basin, year, out_path, reflines=None):
    _progress(0.02, f"Enumerating {year} {basin} best tracks")
    nums, gaps, index_ok = season_roster(basin, year)
    probe = sorted(set(nums) | set(gaps))
    if not probe:
        if not index_ok:
            print(f"SCRIPT FAILED: best-track index unreachable for {year} {basin}.")
            return False
        # Reachable index, zero numbered systems: a quiet young season is a
        # real analysis result, not an error -- render the empty state.
        return _plot_empty_season(basin, year, out_path)
    if not index_ok:
        # Local caches supplied a roster the mirror could not confirm; the
        # chart must say so rather than pass off cached decks as the season.
        _dbg(f"best-track index unreachable; rendering from cached decks only "
             f"({len(probe)} storm(s))")

    storms, missing = [], []
    done = 0

    def _one(n):
        num = f"{n:02d}"
        return num, fetch_bdeck(basin, num, year)

    with ThreadPoolExecutor(max_workers=8) as ex:
        for num, (rows, name) in ex.map(_one, probe):
            done += 1
            _progress(0.05 + 0.75 * done / len(probe),
                      f"Best track {basin}{num}{year}" + (f" ({name})" if name else ""))
            if rows:
                fixes = ace_fixes(rows)
                total = sum(f[3] for f in fixes)
                winds = [f[1] for f in fixes if math.isfinite(f[1])]
                peak = max(winds) if winds else float("nan")
                storms.append({"num": num, "name": name, "fixes": fixes,
                               "total": total, "peak": peak})
            else:
                missing.append(f"{basin}{num}")

    if not storms:
        print(f"SCRIPT FAILED: no usable {year} best-track data for basin {basin}.")
        return False

    _progress(0.85, "Rendering season ACE chart")
    storms.sort(key=lambda s: s["fixes"][0][0])
    season_total = sum(s["total"] for s in storms)
    all_events = sorted((f for s in storms for f in s["fixes"] if f[2]),
                        key=lambda f: f[0])
    last_fix = max(s["fixes"][-1][0] for s in storms)

    fig = plt.figure(figsize=(12, 9), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.32, 0.88, 0.56])
    _style_axes(ax)

    handles, labels, colors = [], [], []

    # Basin total: the bold white staircase (the official-line treatment).
    ts, ys = cum_series(all_events)
    if ts:
        ts.append(last_fix)
        ys.append(ys[-1])
        (ln,) = ax.plot(ts, ys, drawstyle="steps-post", color="white",
                        linewidth=2.6, zorder=7.5,
                        path_effects=[pe.withStroke(linewidth=6.0, foreground="#101010"),
                                      pe.Normal()])
        handles.append(ln)
        labels.append(f"{basin} season total  ACE {season_total:.1f}")
        colors.append("white")

    now = datetime.now(UTC)
    for i, s in enumerate(storms):
        hue = STORM_PALETTE[i % len(STORM_PALETTE)]
        ts, ys = cum_series(s["fixes"])
        (ln,) = ax.plot(ts, ys, drawstyle="steps-post", color="black",
                        linewidth=2.3, zorder=6.0,
                        path_effects=[pe.withStroke(linewidth=5.5, foreground=hue),
                                      pe.Normal()])
        active = (now - s["fixes"][-1][0]).total_seconds() < 24 * 3600
        if active:
            ax.scatter([ts[-1]], [ys[-1]], color="cyan", edgecolors="black",
                       s=70, zorder=10)
        disp = s["name"] or "INVEST"
        peak = f"{s['peak']:.0f} kt" if math.isfinite(s["peak"]) else "n/a"
        handles.append(ln)
        labels.append(f"{disp} ({basin}{s['num']})  ACE {s['total']:.1f} · peak {peak}"
                      + ("  ● active" if active else ""))
        colors.append(hue)

    for spec in reflines or []:
        val, _, lab = spec.partition(":")
        try:
            y = float(val)
        except ValueError:
            continue
        ax.axhline(y, color="white", linestyle="--", linewidth=0.8, alpha=0.6)
        ax.text(0.995, y, (lab or f"{y:g}"), transform=ax.get_yaxis_transform(),
                ha="right", va="bottom", fontsize=8, color="white",
                path_effects=TEXT_OUTLINE)

    ax.set_xlabel("Date (UTC)", fontsize=12, color=GLASS_ACCENT, fontweight="bold")
    ax.set_ylabel("Cumulative ACE ($10^4$ kt$^2$)", fontsize=12,
                  color=GLASS_ACCENT, fontweight="bold")
    ax.set_ylim(bottom=0)
    _zulu_date_axis(ax)

    hdr = (f"Best track through {last_fix:%HZ %b %d %Y}  —  "
           f"{len(storms)} numbered storm{'s' if len(storms) != 1 else ''}, "
           f"season ACE {season_total:.1f}")
    ax.text(0.02, 0.98, hdr, transform=ax.transAxes, color="white",
            fontsize=12, va="top", path_effects=TEXT_OUTLINE)
    notes = []
    if not index_ok:
        notes.append("Best-track index unreachable — cached decks only; "
                     "the season roster may be incomplete")
    if missing:
        notes.append("No public b-deck (excluded): " + ", ".join(missing))
    for i, note in enumerate(notes):
        ax.text(0.02, 0.945 - 0.03 * i, note, transform=ax.transAxes,
                color="#D9D9D9", fontsize=8.8, va="top",
                path_effects=TEXT_OUTLINE)

    _outline_ticks(ax)
    leg = _bottom_glass_legend(fig, ax, handles, labels, colors)
    _credit(fig, ax, leg)
    _apply_header(fig, f"{year} {BASIN_LONG[basin]} Cumulative ACE")
    _save(fig, ax, out_path)
    print(f"Success: season ACE {basin} {year} ({len(storms)} storms, "
          f"total {season_total:.1f}) -> {out_path}")
    return True


# ----------------------------- storm chart ----------------------------------

def plot_storm(ids, out_path):
    basin, num, year = ids["basin"], ids["num"], ids["year"]
    sid = ids["atcf"]
    _progress(0.1, f"Fetching best track for {sid}")
    rows, name = fetch_bdeck(basin, num, year)
    if not rows:
        print(f"SCRIPT FAILED: no best-track data found for {sid}.")
        return False

    _progress(0.7, "Rendering storm ACE chart")
    fixes = ace_fixes(rows)
    times = [f[0] for f in fixes]
    vmax = np.array([f[1] for f in fixes], dtype=float)
    total = sum(f[3] for f in fixes)
    good = np.isfinite(vmax)

    fig = plt.figure(figsize=(12, 9), facecolor=FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.32, 0.86, 0.56])
    _style_axes(ax)

    vplot = vmax[good]
    top = max(float(np.max(vplot)) + 8 if vplot.size else 60, 45)
    lo = max(0.0, (float(np.min(vplot)) if vplot.size else 20) - 8)
    for label, y0, y1, color in SS_BANDS:
        if y0 > top:
            continue
        ax.axhspan(y0, min(y1, top), facecolor=color, alpha=0.2, zorder=0)
        ax.axhline(y0, color="white", linestyle="--", linewidth=0.5, alpha=0.5)
        ax.text(0.01, y0 + 1, label, transform=ax.get_yaxis_transform(),
                color="white", va="bottom", ha="left", fontsize=10,
                fontweight="bold", path_effects=TEXT_OUTLINE, clip_on=True)

    handles, labels, colors = [], [], []
    tarr = np.array(times)
    (ln_v,) = ax.plot(tarr[good], vmax[good], color="black", linewidth=2.3,
                      zorder=6.0,
                      path_effects=[pe.withStroke(linewidth=5.5, foreground="#22D3EE"),
                                    pe.Normal()])
    handles.append(ln_v)
    peak = float(np.max(vplot)) if vplot.size else float("nan")
    labels.append(f"Best-track intensity (kt) · peak {peak:.0f} kt"
                  if math.isfinite(peak) else "Best-track intensity (kt)")
    colors.append("#22D3EE")

    excl = good & np.array([not f[2] for f in fixes])
    if excl.any():
        sc = ax.scatter(tarr[excl], vmax[excl], s=26, facecolors="none",
                        edgecolors=BYLINE_GRAY, linewidths=1.2, zorder=8)
        handles.append(sc)
        labels.append("Fix excluded from ACE (sub-gale, non-tropical, or off-synoptic)")
        colors.append(BYLINE_GRAY)

    ax.set_ylim(lo, top)
    ax.set_ylabel("Wind Speed (kt)", fontsize=12, color=GLASS_ACCENT,
                  fontweight="bold")
    ax.set_xlabel("Date (UTC)", fontsize=12, color=GLASS_ACCENT, fontweight="bold")
    _zulu_date_axis(ax, fmt="%b-%d %HZ")

    ax2 = ax.twinx()
    ax2.set_facecolor("none")
    for sp in ax2.spines.values():
        sp.set_color(GLASS_ACCENT)
        sp.set_linewidth(2.0)
    ax2.tick_params(colors="white")
    ts, ys = cum_series(fixes)
    (ln_a,) = ax2.plot(ts, ys, drawstyle="steps-post", color="white",
                       linestyle="--", linewidth=3, zorder=7.0,
                       path_effects=TEXT_OUTLINE)
    handles.append(ln_a)
    labels.append(f"Cumulative ACE {total:.1f}")
    colors.append("white")
    ax2.set_ylim(0, max(total * 1.15, 1.0))
    ax2.set_ylabel("Cumulative ACE ($10^4$ kt$^2$)", fontsize=12,
                   color=GLASS_ACCENT, fontweight="bold")
    ax2.grid(False)

    hdr = f"Best track through {times[-1]:%HZ %b %d %Y}  —  {sum(1 for f in fixes if f[2])} contributing fixes"
    ax.text(0.02, 0.98, hdr, transform=ax.transAxes, color="white",
            fontsize=12, va="top", path_effects=TEXT_OUTLINE, zorder=9)

    _outline_ticks(ax, ax2)
    leg = _bottom_glass_legend(fig, ax, handles, labels, colors)
    _credit(fig, ax, leg)
    disp = (name or "INVEST").title()
    _apply_header(fig, f"{disp} Cumulative ACE ({sid})")
    _save(fig, ax, out_path)
    print(f"Success: storm ACE {disp} ({sid}, total {total:.1f}) -> {out_path}")
    return True


# ----------------------------- CLI ------------------------------------------

def resolve_ids(query, default_year=None):
    """Storm query -> id dict, tc_diagnostics-style. Accepts WP122026, 12W, WP12.
    Short forms default to the current SEASON year (SH rolls on July 1)."""
    q = (query or "").strip().upper()
    m = re.match(r"^([A-Z]{2})(\d{2})(\d{4})$", q)
    if m and m.group(1) in BASINS:
        basin, num, year = m.group(1), m.group(2), m.group(3)
    else:
        m = re.match(r"^(\d{2})([A-Z])$", q)
        if m and m.group(2) in _BASIN_LETTER_TO_ATCF:
            basin, num = _BASIN_LETTER_TO_ATCF[m.group(2)], m.group(1)
        else:
            m = re.match(r"^([A-Z]{2})(\d{2})$", q)
            if m and m.group(1) in BASINS:
                basin, num = m.group(1), m.group(2)
            else:
                return None
        year = default_year or _season_year(basin)
    return {"atcf": f"{basin}{num}{year}", "basin": basin, "num": num, "year": year}


def _main(argv=None):
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(
        description="FrostByte cumulative ACE analysis charts (season / storm).")
    ap.add_argument("mode", choices=["season", "storm"])
    ap.add_argument("target",
                    help="basin for season mode (AL EP CP WP IO SH, or atl/epac/"
                         "cpac/wpac/nio/shem); storm id for storm mode "
                         "(e.g. WP122026, 12W)")
    ap.add_argument("--year", default=None, help="override season year (default current)")
    ap.add_argument("--out", default=None, help="output PNG path")
    ap.add_argument("--refline", action="append", metavar="VALUE[:LABEL]",
                    help="season mode: horizontal reference line, e.g. "
                         "126.1:'NOAA above-normal'; repeatable")
    args = ap.parse_args(argv)

    if args.year:
        args.year = args.year.strip()
        if not re.fullmatch(r"\d{4}", args.year):
            print(f"SCRIPT FAILED: --year must be a 4-digit year, got '{args.year}'.")
            return 1

    if args.mode == "season":
        basin = BASIN_ALIASES.get(args.target.strip().upper())
        if not basin:
            print(f"SCRIPT FAILED: '{args.target}' is not a recognizable basin "
                  f"(use AL EP CP WP IO SH or atl/epac/cpac/wpac/nio/shem).")
            return 1
        year = args.year or _season_year(basin)
        out = args.out or os.path.join(OUTPUT_DIR, f"tc_ace_season_{basin}{year}.png")
        ok = plot_season(basin, year, out, reflines=args.refline)
    else:
        ids = resolve_ids(args.target, default_year=args.year)
        if not ids:
            print(f"SCRIPT FAILED: '{args.target}' is not a recognizable storm id.")
            return 1
        out = args.out or os.path.join(OUTPUT_DIR, f"tc_ace_{ids['atcf']}.png")
        ok = plot_storm(ids, out)

    if not ok:
        return 1
    print(f"Saved: {os.path.abspath(out)}")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
