#!/usr/bin/env python3
"""
tc_recon.py -- FrostByte NOAA / USAF Hurricane Hunter reconnaissance products
==============================================================================

Tropical-Tidbits-style aircraft recon charts in the FrostByte look, built from
the raw High-Density Observation (HDOB) telemetry the Hurricane Hunters
transmit every 10 minutes while on station:

  list                 Inventory recent recon missions (per basin): aircraft,
                       mission id, storm, ob count, time span, peak flight-level
                       / SFMR surface wind, minimum extrapolated pressure.

  plot                 Render the products for one mission (default: the most
                       recently reporting one): a storm-centered FLIGHT-TRACK
                       MAP (wind barbs + SFMR dots colored on the house
                       Saffir-Simpson palette, vortex-fix markers), a
                       TIME-SERIES dashboard (FL/peak/SFMR winds, extrapolated
                       surface pressure or D-value + geopotential height,
                       temp/dewpoint + SFMR rain rate), and a CLOSE-IN of the
                       aircraft's last half hour (every-minute barbs, each
                       tagged with its extrapolated surface pressure, the
                       lowest boxed red, plus a wind/pressure strip chart).

Data sources (all public, no auth -- same host the NHC recon page reads):
  - HDOB:  https://www.nhc.noaa.gov/archive/recon/<YYYY>/AHONT1/  (Atlantic, URNT15)
                                              .../AHOPN1/          (E+C Pacific, URPN15)
    The archive directory updates in near-real-time (files land minutes after
    transmission), so it serves BOTH live missions and past seasons; files are
    immutable and cached under data/recon_cache/.
  - Vortex Data Messages (center fixes): REPNT2 / REPPN2 (URNT12 / URPN12).

HDOB decode follows the National Hurricane Operations Plan (FCM-P12) Appendix G:
  ObTime Lat Lon StaticPress GeoHgt XXXX Temp DewPt Wind Peak SFMRpk SFMRrain QC
  * pressures are tenths of hPa with the thousands digit dropped (0158 = 1015.8);
  * XXXX is the extrapolated surface pressure while the aircraft flies below the
    550-hPa surface (static pressure > 550.0 hPa) and the D-VALUE (m, 5000+|D|
    when negative) above it -- verified live on NOAA2 0805A ERIN 2025-08-16,
    where the field flips 0102 -> 0282 exactly as static pressure crosses 550.0;
  * winds are dddfff (deg/kt), missing groups are /-filled -- and occasionally
    ABSENT entirely (NOAA9 G-IV sets drop the XXXX group when static pressure is
    missing), so the line decoder maps trailing groups from the END of the line;
  * QC flags: first digit position/pressure, second digit met. Position-flagged
    obs are dropped from the map; met-flagged values are RETAINED (the NHC/TT
    displays show them, and e.g. every ascent leg flags T/Td as questionable).

Reuses the FrostByte theme helpers from the tropical family (tc_shear_closeup's
map chrome, tc_diagnostics' chart chrome). Interpreter: ./.venv-1/bin/python3.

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
import json
import math
import argparse
import textwrap
from datetime import datetime, timedelta, timezone

import numpy as np

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
from matplotlib.patches import FancyBboxPatch, Rectangle
from matplotlib.lines import Line2D

import requests
import fb_softfail            # records a layer this file draws but loses

UTC = timezone.utc
ARCHIVE = "https://www.nhc.noaa.gov/archive/recon/{year}/{prod}/"
# The Tropical Cyclone Plan of the Day (CARCAH PIL REPRPD) lists the *scheduled*
# recon sorties. Primary source is the NHC archive above (prod "REPRPD", same
# cache); this Iowa State AFOS mirror is the fallback for the latest issuance.
TCPOD_IEM_URL = ("https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
                 "?pil=REPRPD&limit=1&fmt=text")
UA = {"User-Agent": "Mozilla/5.0 FrostByte/1.0"}
# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)
CACHE_DIR = os.path.join("data", "recon_cache")

# Basin -> archive product ids + display label. The archive files inside carry
# the WMO headings (URNT15/URPN15 HDOB, URNT12/URPN12 VDM, UZNT13/UZPN13 TEMP
# DROP -- note REPNT3/REPPN3 are the DROPSONDES, not HDOBs, despite the "3").
# There has been no WPac recon since 1987, so ATL + E/C-Pac is the whole world.
BASIN_PRODUCTS = {
    "atl":  {"hdob": "AHONT1", "vdm": "REPNT2", "drops": "REPNT3",
             "label": "Atlantic"},
    "epac": {"hdob": "AHOPN1", "vdm": "REPPN2", "drops": "REPPN3",
             "label": "E/C Pacific"},
}

# Callsign -> pretty aircraft label for headers/list output.
_NOAA_AIRCRAFT = {
    "NOAA2": 'NOAA WP-3D Orion N42RF "Kermit"',
    "NOAA3": 'NOAA WP-3D Orion N43RF "Miss Piggy"',
    "NOAA9": "NOAA Gulfstream IV-SP N49RF",
}


def aircraft_label(callsign):
    cs = str(callsign or "").upper()
    if cs in _NOAA_AIRCRAFT:
        return _NOAA_AIRCRAFT[cs]
    if re.match(r"^AF\d{3}$", cs):
        return "USAF WC-130J, 53rd WRS Hurricane Hunters"
    if cs.startswith("NOAA"):
        return "NOAA aircraft"
    return "recon aircraft"


# Home fields, drawn on the track map as a take-off/recovery reference when they
# fall inside the map window. USAF 53rd WRS flies from Keesler AFB; NOAA's
# Aircraft Operations Center moved from MacDill to Lakeland Linder (KLAL) in 2017.
RECON_BASES = {
    "usaf": {"name": "Keesler AFB", "icao": "KBIX", "lat": 30.41, "lon": -88.92},
    "noaa": {"name": "NOAA AOC · Lakeland", "icao": "KLAL", "lat": 27.99, "lon": -82.02},
}


def mission_home_base(callsign):
    """Home base dict for the aircraft flying a mission, or None. AF### = USAF
    (Keesler); NOAA# = NOAA AOC (Lakeland). The actual sortie may stage from a
    forward field, so this is a reference marker, not a claim about this flight."""
    cs = str(callsign or "").upper()
    if re.match(r"^AF\d{2,3}$", cs):
        return RECON_BASES["usaf"]
    if cs.startswith("NOAA"):
        return RECON_BASES["noaa"]
    return None


# =============================================================================
#  FrostByte theme (shared palette; header/badge helpers imported guarded)
# =============================================================================
FIG_BG_COLOR = "#333333"
AXES_BG_COLOR = "#2B2B2B"
GLASS_ACCENT = "#00BFFF"
GLASS_FILL = "#222A35"
GRID_COLOR = "#555555"
BYLINE_GRAY = "#9AA0A6"
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()]
LINE_OUTLINE = [pe.withStroke(linewidth=1.5, foreground="black"), pe.Normal()]
# Axis-TITLE halo: a thin black core for crispness on the dark panel, then a
# cyan ring so the labels read as part of the glass-accent frame.
CYAN_OUTLINE = [pe.withStroke(linewidth=3.4, foreground="black"),
                pe.withStroke(linewidth=2.2, foreground=GLASS_ACCENT), pe.Normal()]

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
    from forecast_meteogram import draw_title_plate, resolve_badge_icon
except Exception:                                        # pragma: no cover
    draw_title_plate = resolve_badge_icon = None

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:
    draw_map_watermark = None
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None


def _dbg(msg):
    """Visible [recon] progress line on stderr (terminal + GUI job log)."""
    print(f"[recon] {msg}", file=sys.stderr, flush=True)


# Wind color scale: the house Saffir-Simpson palette (tropical_outlook_atl's
# get_category_color) extended downward with two sub-TD bins so light-wind
# ferry legs still read against the dark map.
WIND_BOUNDS = [0, 20, 34, 64, 83, 96, 113, 130, 160]
WIND_COLORS = ["#3E5E8E", "#00BFFF", "#00FA9A", "#FFD700",
               "#FFA500", "#FF4500", "#DA70D6", "#FF00FF"]
WIND_LABELS = ["", "TD", "TS", "Cat 1", "Cat 2", "Cat 3", "Cat 4", "Cat 5"]


def wind_cmap():
    cmap = mcolors.ListedColormap(WIND_COLORS)
    cmap.set_over("#FFFFFF")
    norm = mcolors.BoundaryNorm(WIND_BOUNDS, cmap.N)
    return cmap, norm


def _sfc_reduction(p_stat):
    """Vectorized flight-level -> 10-m wind reduction factor from the
    flight-level static pressure, per the NHC/HRD operational shorthand built
    on the Franklin/Black/Valde (2003) dropsonde ratios: ~0.90 from 700 mb,
    ~0.80 from 850 mb, ~0.75 from 925 mb and below (linear between). NaN above
    ~650 mb -- ferry / G-IV levels have no meaningful surface estimate."""
    p = np.asarray(p_stat, dtype=float)
    fac = np.interp(p, [700.0, 850.0, 925.0], [0.90, 0.80, 0.75])
    return np.where((p >= 650.0) & (p <= 1020.0), fac, np.nan)


# =============================================================================
#  Fetch layer -- NHC recon archive (near-real-time directory)
# =============================================================================
def _index_cache_path(prod, year):
    return os.path.join(CACHE_DIR, f"index_{prod}_{year}.json")


# What this process could not read from the archive, so a scan that found no
# missions can tell "nothing flew" from "could not look". Listings as
# (prod, year); files as a count.
_UNREAD = {"listings": set(), "files": 0}

# `plot` found no mission to render, and the scan behind that answer read
# everything it asked for: nothing flew, which is not a failure. The tropical
# auto-build (fb_trop_auto.EXIT_NOTHING) books this as a finished run on the
# normal refresh, where exit 1 put an unflown storm -- most East Pacific
# storms, and every invest -- on the 45-minute retry leash with a "failed"
# line each time. Not 3-5: tc_discussion already uses those for real failures.
EXIT_NO_FLIGHTS = 10

# Why, in the words the Tropical tab uses for the same outcome
# (fb_trop_auto.NOTHING_SAID["recon"]), for the NOTHING_TO_MAKE line
# cmd_plot prints beside that exit code.
NOTHING_SAID = "no aircraft has flown it"


def list_archive_files(prod, year, timeout=30, index_ttl_s=120):
    """Filenames in the archive directory for `prod`/`year`, sorted by the
    embedded transmission stamp. The listing is cached briefly (immutable past
    seasons could cache forever, but 2 min keeps live missions fresh); on a
    fetch failure a stale cache is served rather than failing the run."""
    cpath = _index_cache_path(prod, year)
    cached = None
    try:
        with open(cpath) as fh:
            cached = json.load(fh)
        age = datetime.now(UTC).timestamp() - cached.get("t", 0)
        if age < index_ttl_s or str(year) != str(datetime.now(UTC).year):
            return cached["files"]
    except Exception:
        cached = None
    url = ARCHIVE.format(year=year, prod=prod)
    try:
        r = requests.get(url, headers=UA, timeout=timeout)
        r.raise_for_status()
        # Obs products are 'PROD-KNHC.<stamp>.txt'; the TCPOD is bare
        # 'REPRPD.<stamp>.txt' (no office suffix) -- accept either.
        files = sorted(set(re.findall(rf'href="({prod}(?:-\w+)?\.\d{{12}}\.txt)"', r.text)),
                       key=lambda f: f.rsplit(".", 2)[-2])
    except Exception as e:
        if cached:
            _dbg(f"{prod}/{year} listing fetch failed ({e}); using cached index")
            return cached["files"]
        _dbg(f"{prod}/{year} listing unavailable: {e}")
        _UNREAD["listings"].add((prod, str(year)))
        return []
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(cpath, "w") as fh:
            json.dump({"t": datetime.now(UTC).timestamp(), "files": files}, fh)
    except Exception:
        pass
    return files


# The archive above is NOT real time. On 2026-09-26 it sat at NOAA3's HDOB 33
# (00:53Z) for over half an hour while the aircraft kept transmitting 34, 35
# and 36 -- so Generate redrew the same close-in again and again, on a mission
# still in progress. Iowa State's AFOS mirror had each message within ~2 min,
# under the same PIL the archive files its directories by (AHOPN1, REPNT2,
# ...), in byte-identical text. So a live scan reads the archive for the body
# of the window and the mirror for the tail it has not caught up on. Mirror
# copies are kept IN MEMORY only: the disk cache stays the archive's own
# immutable files, and the archive's copy wins once it posts.
LIVE_TAIL_URL = ("https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
                 "?pil={pil}&limit={n}&fmt=text")
LIVE_TAIL_N = 40              # ~6 h of one aircraft's HDOBs; ~2 h with three up
LIVE_TAIL_REACH_H = 12        # only a window ending this close to now asks
_LIVE_TEXT = {}               # synthesized archive fname -> mirror text
_LIVE_DONE = set()            # prods already asked this process
_WMO_HDR = re.compile(r"^([A-Z]{4}\d{2})\s+([A-Z]{4})\s+(\d{2})(\d{2})(\d{2})\b",
                      re.M)


def _wmo_stamp(dd, hh, mi, now):
    """A WMO heading's DDHHMM as a datetime: the latest such day-of-month at or
    before `now` (+1 h of clock slack), so a message sent on the 30th still
    reads as last month on the 1st."""
    dd, hh, mi = int(dd), int(hh), int(mi)
    y, m = now.year, now.month
    for _ in range(3):
        try:
            t = datetime(y, m, dd, hh, mi, tzinfo=UTC)
            if t <= now + timedelta(hours=1):
                return t
        except ValueError:
            pass
        y, m = (y, m - 1) if m > 1 else (y - 1, 12)
    return None


def fetch_live_tail(prod, timeout=12):
    """{archive-style fname: text} for the newest `prod` messages on the IEM
    mirror. Asked once per process; a miss just means archive-only."""
    if prod in _LIVE_DONE:
        return {k: v for k, v in _LIVE_TEXT.items() if k.startswith(prod + "-")}
    _LIVE_DONE.add(prod)
    try:
        r = requests.get(LIVE_TAIL_URL.format(pil=prod, n=LIVE_TAIL_N),
                         headers=UA, timeout=timeout)
        r.raise_for_status()
        raw = r.text
    except Exception as e:
        _dbg(f"{prod} live tail unavailable ({e}); archive only")
        return {}
    now = datetime.now(UTC)
    got = {}
    for chunk in raw.split("\x01"):
        body = chunk.replace("\x03", "").strip("\r\n")
        m = _WMO_HDR.search(body)
        if not m or not body.strip():
            continue
        t = _wmo_stamp(m.group(3), m.group(4), m.group(5), now)
        if t is None:
            continue
        fname = f"{prod}-{m.group(2)}.{t:%Y%m%d%H%M}.txt"
        # Newest first from IEM: a correction re-sent under the same stamp
        # arrives before the original, and it is the one to keep.
        got.setdefault(fname, "\n" + body + "\n")
    _LIVE_TEXT.update(got)
    return got


def _file_stamp(fname):
    """Transmission datetime encoded in an archive filename, or None."""
    m = re.search(r"\.(\d{12})\.txt$", fname)
    if not m:
        return None
    try:
        return datetime.strptime(m.group(1), "%Y%m%d%H%M").replace(tzinfo=UTC)
    except ValueError:
        return None


def fetch_archive_text(prod, year, fname, timeout=20):
    """One archive file's text, via the immutable per-file disk cache."""
    fdir = os.path.join(CACHE_DIR, str(year))
    fpath = os.path.join(fdir, fname)
    try:
        with open(fpath, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except Exception:
        pass
    if fname in _LIVE_TEXT:          # the archive has not posted it yet
        return _LIVE_TEXT[fname]
    url = ARCHIVE.format(year=year, prod=prod) + fname
    try:
        r = requests.get(url, headers=UA, timeout=timeout)
        r.raise_for_status()
        txt = r.text
    except Exception as e:
        _dbg(f"fetch failed {fname}: {e}")
        _UNREAD["files"] += 1
        return None
    try:
        os.makedirs(fdir, exist_ok=True)
        with open(fpath, "w", encoding="utf-8") as fh:
            fh.write(txt)
    except Exception:
        pass
    return txt


def _window_files(prod, year, t0, t1):
    """Archive filenames for `prod` whose transmission stamp falls in [t0, t1].
    Spans a year boundary transparently (a New Year's Eve mission is unlikely
    but free to support)."""
    years = {t0.year, t1.year, int(year)} if year else {t0.year, t1.year}
    out = []
    for yr in sorted(years):
        for f in list_archive_files(prod, yr):
            st = _file_stamp(f)
            if st and t0 <= st <= t1:
                out.append((yr, f))
    now = datetime.now(UTC)
    if t1 >= now - timedelta(hours=LIVE_TAIL_REACH_H):
        have = {f for _yr, f in out}
        for f in fetch_live_tail(prod):
            st = _file_stamp(f)
            if st and t0 <= st <= t1 and f not in have:
                out.append((st.year, f))
    out.sort(key=lambda p: p[1].rsplit(".", 2)[-2])
    return out


# =============================================================================
#  HDOB decode  (NHOP Appendix G; tolerant of /-fill and absent groups)
# =============================================================================
def _tenths_pressure(tok):
    """'7544' -> 754.4 hPa; '0158' -> 1015.8 (thousands digit re-added)."""
    if not re.match(r"^\d{4}$", tok or ""):
        return np.nan
    v = int(tok) / 10.0
    return v + 1000.0 if v < 100.0 else v


def _signed_tenths(tok):
    if not re.match(r"^[+-]\d{3}$", tok or ""):
        return np.nan
    return int(tok) / 10.0


def _int_or_nan(tok):
    return float(int(tok)) if re.match(r"^\d+$", tok or "") else np.nan


def decode_hdob_line(line, static_p_hint=None):
    """Decode one HDOB data line to a dict, or None if it isn't one.

    Handles the standard 13-token line, /-filled missing values, and the
    observed malformed variant where the XXXX group is entirely absent (the
    trailing 6 met groups are therefore mapped from the END of the token list).
    """
    toks = line.split()
    if len(toks) < 6 or not re.match(r"^\d{6}$", toks[0]):
        return None
    m_lat = re.match(r"^(\d{2})(\d{2})([NS])$", toks[1])
    m_lon = re.match(r"^(\d{3})(\d{2})([EW])$", toks[2])
    if not (m_lat and m_lon):
        return None
    lat = int(m_lat.group(1)) + int(m_lat.group(2)) / 60.0
    if m_lat.group(3) == "S":
        lat = -lat
    lon = int(m_lon.group(1)) + int(m_lon.group(2)) / 60.0
    if m_lon.group(3) == "W":
        lon = -lon

    qc = toks[-1] if re.match(r"^\d{2}$", toks[-1]) else None
    mid = toks[3:-1] if qc else toks[3:]
    if len(mid) < 8:
        return None                                   # garbled beyond repair

    p_stat = _tenths_pressure(mid[0])
    ght = _int_or_nan(mid[1]) if re.match(r"^\d{5}$", mid[1] or "") else np.nan
    # Trailing groups counted from the END (see docstring): temp dew wind pk sfmr rain.
    t_air = _signed_tenths(mid[-6])
    t_dew = _signed_tenths(mid[-5])
    wdir = wspd = np.nan
    m_w = re.match(r"^(\d{3})(\d{3})$", mid[-4] or "")
    if m_w:
        wdir, wspd = float(m_w.group(1)), float(m_w.group(2))
        if not (0 <= wdir <= 360):
            wdir = wspd = np.nan
    pk = _int_or_nan(mid[-3])
    sfmr = _int_or_nan(mid[-2])
    rain = _int_or_nan(mid[-1])

    # XXXX only exists when the line carries all 9 middle groups.
    p_sfc = d_val = np.nan
    if len(mid) >= 9 and re.match(r"^\d{4}$", mid[2] or ""):
        p_ref = p_stat if np.isfinite(p_stat) else static_p_hint
        if p_ref is not None and np.isfinite(p_ref) and p_ref > 550.0:
            p_sfc = _tenths_pressure(mid[2])
        else:
            d = float(int(mid[2]))
            d_val = 5000.0 - d if d >= 5000.0 else d

    pos_q = alt_q = False
    met_q = "0"
    if qc:
        pos_q = qc[0] in "13"
        alt_q = qc[0] in "23"
        met_q = qc[1]
    if alt_q:
        p_stat = ght = p_sfc = d_val = np.nan

    return {"hhmmss": toks[0], "lat": lat, "lon": lon, "p_stat": p_stat,
            "ght": ght, "p_sfc": p_sfc, "d_val": d_val, "temp": t_air,
            "dewp": t_dew, "wdir": wdir, "wspd": wspd, "peak": pk,
            "sfmr": sfmr, "rain": rain, "pos_q": pos_q, "met_q": met_q}


_HDOB_HDR = re.compile(
    r"^(\S+)\s+(\S+)\s+(.*?)\s+HDOB\s+(\d+)\s+(\d{8})\s*(CCA|COR)?\s*$")


def parse_hdob_message(text, xmit_dt=None):
    """Parse one archive HDOB file -> dict(callsign, mission, storm, obset,
    obs=[...]) or None.

    Obs carry only HHMMSS; the date comes from the header. Around midnight the
    header date and an ob's wall clock can disagree by a day in either
    direction (a 0003Z file holding 2353Z obs, or a set that rolls 23->00
    mid-file), so when the file's transmission stamp is known each ob picks the
    header-date-±1-day candidate CLOSEST to transmission time (obs are sent
    within minutes of being taken). Fallback: first-ob-hour rollover heuristic.
    """
    hdr = None
    obs = []
    base_date = None
    first_hh = None
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln in ("$$", ";"):
            continue
        if hdr is None:
            m = _HDOB_HDR.match(ln)
            if m and not ln.startswith(("URNT", "URPN", "URPA")):
                storm = re.sub(r"\s+", " ", m.group(3)).strip().upper()
                # AF training flights (WXWXA) stamp a numeric blob in the
                # storm-name slot; give those a readable label.
                if re.fullmatch(r"\d{6,}", storm):
                    storm = "TRAINING"
                hdr = {"callsign": m.group(1).upper(),
                       "mission": m.group(2).upper(),
                       "storm": storm, "obset": int(m.group(4))}
                try:
                    base_date = datetime.strptime(m.group(5), "%Y%m%d").replace(tzinfo=UTC)
                except ValueError:
                    return None
            continue
        ob = decode_hdob_line(ln, static_p_hint=(obs[-1]["p_stat"] if obs else None))
        if ob is None:
            continue
        hh, mm, ss = int(ob["hhmmss"][:2]), int(ob["hhmmss"][2:4]), int(ob["hhmmss"][4:6])
        if first_hh is None:
            first_hh = hh
        try:
            base = base_date.replace(hour=hh, minute=mm, second=ss)
        except ValueError:
            continue
        if xmit_dt is not None:
            ob["t"] = min((base + timedelta(days=d) for d in (-1, 0, 1)),
                          key=lambda c: abs((c - xmit_dt).total_seconds()))
        else:
            ob["t"] = base + timedelta(days=(1 if hh < first_hh - 12 else 0))
        obs.append(ob)
    if hdr is None or not obs:
        return None
    hdr["obs"] = obs
    return hdr


# =============================================================================
#  Vortex Data Messages (URNT12 / URPN12)
# =============================================================================
def parse_vdm(text, xmit_dt):
    """Parse one VDM -> dict(t, lat, lon, mslp, extrap, max_fl_wind_kt, eye,
    atcf, callsign, mission, storm) with Nones where absent; or None."""
    if "VORTEX DATA MESSAGE" not in text.upper():
        return None
    out = {"t": None, "lat": None, "lon": None, "mslp": None, "extrap": False,
           "max_fl_wind": None, "eye": None, "atcf": None,
           "callsign": None, "mission": None, "storm": None}
    m = re.search(r"VORTEX DATA MESSAGE\s+(\w+)", text, re.I)
    if m:
        out["atcf"] = m.group(1).upper()
    m = re.search(r"^A\.\s*(\d{1,2})/(\d{2}):?(\d{2}):?(\d{2})Z?", text, re.M)
    if m and xmit_dt:
        day, hh, mm, ss = (int(g) for g in m.groups())
        # Month/year from the transmission stamp; a fix "day" far ahead of the
        # transmission day means the fix was late last month.
        base = xmit_dt.replace(day=1)
        if day > xmit_dt.day + 7:
            base = (base - timedelta(days=1)).replace(day=1)
        try:
            out["t"] = base.replace(day=day, hour=hh, minute=mm, second=ss)
        except ValueError:
            pass
    m = re.search(r"^B\.?\s*([\d.]+)\s*deg\s*([NS])\s*([\d.]+)\s*deg\s*([EW])",
                  text, re.M | re.I)
    if m:
        out["lat"] = float(m.group(1)) * (-1 if m.group(2).upper() == "S" else 1)
        out["lon"] = float(m.group(3)) * (-1 if m.group(4).upper() == "W" else 1)
    m = re.search(r"^D\.\s*(EXTRAP\s+)?(\d{3,4})\s*MB", text, re.M | re.I)
    if m:
        out["mslp"] = float(m.group(2))
        out["extrap"] = bool(m.group(1))
    m = re.search(r"MAX FL WIND\s+(\d+)\s*KT", text, re.I)
    if m:
        out["max_fl_wind"] = float(m.group(1))
    m = re.search(r"^F\.\s*(.+)$", text, re.M)
    if m and "NA" != m.group(1).strip().upper():
        out["eye"] = m.group(1).strip()
    m = re.search(r"^U\.\s*(\S+)\s+(\S+)\s+(.*?)\s+OB", text, re.M)
    if m:
        out["callsign"] = m.group(1).upper()
        out["mission"] = m.group(2).upper()
        out["storm"] = m.group(3).strip().upper()
    return out if out["t"] or out["lat"] is not None else None


def fetch_vdms(basin, year, t0, t1):
    """All parseable VDMs for `basin` transmitted in [t0, t1]."""
    prod = BASIN_PRODUCTS[basin]['vdm']
    vdms = []
    for yr, f in _window_files(prod, year, t0, t1):
        txt = fetch_archive_text(prod, yr, f)
        if not txt:
            continue
        v = parse_vdm(txt, _file_stamp(f))
        if v:
            vdms.append(v)
    return vdms


# =============================================================================
#  Dropsonde TEMP DROP messages (UZNT13 / UZPN13, archive dirs REPNT3 / REPPN3)
# =============================================================================
# WMO FM 37 TEMP DROP: XXAA = mandatory levels (P/height/T/Td/wind), XXBB =
# significant T/Td levels, 21212 = significant wind levels, 61616 = mission
# line, 62626 = remarks (MBL/DLM/WL150 winds, REL release + SPG splash points).
_STD_LEVELS = [("99", None), ("00", 1000), ("92", 925), ("85", 850),
               ("70", 700), ("50", 500), ("40", 400), ("30", 300),
               ("25", 250), ("20", 200), ("15", 150), ("10", 100)]


def _tt_temp(group):
    """'TTTDD' -> (T, Td) °C. T sign rides on tenths-digit parity (odd = neg);
    DD is the dewpoint DEPRESSION: <=50 in tenths, >=56 whole °C minus 50."""
    t = td = np.nan
    if not group or len(group) < 5:
        return t, td
    ttt, dd = group[:3], group[3:5]
    if re.match(r"^\d{3}$", ttt):
        v = int(ttt)
        t = -v / 10.0 if v % 2 else v / 10.0
        if re.match(r"^\d{2}$", dd):
            d = int(dd)
            if d <= 50 or d >= 56:
                td = t - (d / 10.0 if d <= 50 else float(d - 50))
    return t, td


def _tt_wind(group, kt=True):
    """'dddff' -> (dir °, spd kt). Direction is coded to the nearest 5°; the
    units-digit remainder folds hundreds into the speed (17117 = 170°/117 kt)."""
    if not group or not re.match(r"^\d{5}$", group):
        return np.nan, np.nan
    ddd, ff = int(group[:3]), int(group[3:])
    r = ddd % 5
    d, spd = ddd - r, float(ff + 100 * r)
    if d > 360:
        return np.nan, np.nan
    if not kt:
        spd *= 1.94384
    return float(d % 360), spd


def _std_height(code, hhh):
    """Mandatory-level 'hhh' -> geopotential height (m), per-level offsets."""
    if not re.match(r"^\d{3}$", hhh or ""):
        return np.nan
    v = int(hhh)
    if code == "00":
        return float(v) if v <= 500 else float(500 - v)     # below-MSL coding
    if code == "92":
        return float(v + (1000 if v < 300 else 0))
    if code == "85":
        return float(v + 1000)
    if code == "70":
        return float(v + (3000 if v < 500 else 2000))
    if code in ("50", "40", "30"):
        return float(v * 10)
    return float(v * 10 + (10000 if v < 500 else 0))         # 250/200/150/100


def _sig_pressure(ppp):
    """Significant-level 'PPP' -> hPa (thousands digit dropped)."""
    if not re.match(r"^\d{3}$", ppp or ""):
        return np.nan
    v = float(ppp)
    return v + 1000.0 if v < 100.0 else v


def _nearest_day_time(hhmmss, ref):
    """HHMMSS + reference datetime -> the candidate datetime nearest `ref`."""
    try:
        hh, mm, ss = int(hhmmss[:2]), int(hhmmss[2:4]), int(hhmmss[4:6])
        base = ref.replace(hour=hh, minute=mm, second=ss, microsecond=0)
    except (ValueError, AttributeError):
        return None
    return min((base + timedelta(days=d) for d in (-1, 0, 1)),
               key=lambda c: abs((c - ref).total_seconds()))


def parse_temp_drop(text, xmit_dt):
    """Parse one TEMP DROP file -> dict(callsign, mission, storm, ob, cca,
    levels merged+sorted by pressure desc, rel/spg points, MBL/DLM/WL150 winds,
    lat/lon/time of the drop) or None if it isn't a decodable drop."""
    if "XXAA" not in text and "XXBB" not in text:
        return None
    toks = text.split()

    def _section(name, stops):
        try:
            i = toks.index(name)
        except ValueError:
            return []
        j = i + 1
        while j < len(toks) and toks[j] not in stops:
            j += 1
        return toks[i + 1:j]

    aa = _section("XXAA", {"XXBB", "21212", "31313", "61616", "62626"})
    bb = _section("XXBB", {"21212", "31313", "61616", "62626"})
    ww = _section("21212", {"31313", "61616", "62626", "XXAA", "XXBB"})

    lv = {}                                     # P -> level dict

    def _lev(p):
        key = round(float(p), 1)
        return lv.setdefault(key, {"p": key, "h": np.nan, "t": np.nan,
                                   "td": np.nan, "wdir": np.nan, "wspd": np.nan})

    kt = True
    launch_pos = None
    if len(aa) >= 4:
        m = re.match(r"^(\d{2})(\d{2})(\d)$", aa[0]) or re.match(r"^(\d{2})(\d{2})(.)$", aa[0])
        wind_top = 0
        if m:
            kt = int(m.group(1)) > 50           # day+50 flags knots
            wind_top = int(m.group(3)) * 100 if m.group(3).isdigit() else -1
        if aa[1].startswith("99") and re.match(r"^\d{5}$", aa[1]) \
                and re.match(r"^\d{5}$", aa[2] or ""):
            la = int(aa[1][2:]) / 10.0
            qc, lo = int(aa[2][0]), int(aa[2][1:]) / 10.0
            if qc in (3, 5):
                la = -la
            if qc in (5, 7):
                lo = -lo
            launch_pos = (la, lo)
        i, exp = 4, 0
        while i < len(aa):
            g = aa[i]
            if g[:2] == "88":                   # tropopause (88999 = none)
                i += 1 if g == "88999" else 3
                continue
            if g[:2] in ("77", "66"):           # max-wind group
                i += 1 if g[2:] == "999" else 2
                continue
            code = g[:2]
            while exp < len(_STD_LEVELS) and _STD_LEVELS[exp][0] != code:
                exp += 1
            if exp >= len(_STD_LEVELS):
                break                           # lost sync; keep what we have
            p_std = _STD_LEVELS[exp][1]
            if code == "99":
                p_val = _sig_pressure(g[2:])
            else:
                p_val = float(p_std)
            # Decode the whole triplet BEFORE creating the level: when the
            # surface lies below a mandatory surface (920-hPa eye!), the
            # message still carries that level as "00/// ///// /////" -- a
            # placeholder that must not become a phantom empty level.
            t = td = wd = ws = np.nan
            if i + 1 < len(aa):
                t, td = _tt_temp(aa[i + 1])
            consumed = 2
            if wind_top >= 0 and np.isfinite(p_val) and p_val >= wind_top - 0.5 \
                    and i + 2 < len(aa):
                wd, ws = _tt_wind(aa[i + 2], kt)
                consumed = 3
            h = 0.0 if code == "99" else _std_height(code, g[2:])
            has_data = np.isfinite(t) or np.isfinite(ws) \
                or (code != "99" and np.isfinite(h))
            keep_sfc = code == "99" and np.isfinite(p_val) \
                and (has_data or g[2:] != "000")
            if np.isfinite(p_val) and (has_data or keep_sfc):
                rec = _lev(p_val)
                rec["h"] = h
                if np.isfinite(t):
                    rec["t"], rec["td"] = t, td
                if np.isfinite(ws):
                    rec["wdir"], rec["wspd"] = wd, ws
            i += consumed
            exp += 1

    def _pairs(sec, start, decode):
        i = start
        while i + 1 < len(sec):
            g0 = sec[i]
            if not (re.match(r"^\d{5}$", g0) and g0[0] == g0[1]):
                break                           # nn index digits must match
            p_val = _sig_pressure(g0[2:])
            if np.isfinite(p_val):
                decode(p_val, sec[i + 1])       # creates the level only on
            i += 2                              # a successful decode

    def _bb_dec(p_val, g):
        t, td = _tt_temp(g)
        if np.isfinite(t):
            rec = _lev(p_val)
            rec["t"], rec["td"] = t, td

    def _ww_dec(p_val, g):
        wd, ws = _tt_wind(g, kt)
        if np.isfinite(ws):
            rec = _lev(p_val)
            rec["wdir"], rec["wspd"] = wd, ws

    _pairs(bb, 4 if len(bb) >= 4 else len(bb), _bb_dec)   # skip YYGGId+position
    _pairs(ww, 0, _ww_dec)                # 21212 pairs start immediately

    if not lv:
        return None

    m = re.search(r"61616\s+(\S+)\s+(\S+)\s+(.*?)\s+OB\s+(\d+)\s*(CCA|COR)?",
                  text)
    if not m:
        return None
    storm = re.sub(r"\s+", " ", m.group(3)).strip().upper()
    if re.fullmatch(r"\d{6,}", storm):
        storm = "TRAINING"
    out = {"callsign": m.group(1).upper(), "mission": m.group(2).upper(),
           "storm": storm, "ob": int(m.group(4)), "cca": bool(m.group(5))}

    # 62626 remarks hard-wrap MID-TOKEN ("DLM WND 2\n1512", "...08394\nW"), so
    # every field is searched in BOTH readings: newline-as-space (wrap fell on
    # a real token boundary) and newline-removed (wrap split a token).
    rem_a = rem_b = ""
    mr = re.search(r"62626(.*?)(?:=|$)", text, re.S)
    if mr:
        rem_a = " ".join(mr.group(1).split())
        rem_b = " ".join(mr.group(1).replace("\n", "").split())

    def _rem_search(pat):
        return re.search(pat, rem_a) or re.search(pat, rem_b)

    out["rel"] = out["spg"] = None
    for key in ("REL", "SPG"):
        mm2 = _rem_search(
            rf"{key}\s*(\d{{4}})\s*([NS])\s*(\d{{5}})\s*([EW])\s*(\d{{6}})")
        if mm2:
            la = int(mm2.group(1)) / 100.0 * (-1 if mm2.group(2) == "S" else 1)
            lo = int(mm2.group(3)) / 100.0 * (-1 if mm2.group(4) == "W" else 1)
            out[key.lower()] = {"lat": la, "lon": lo,
                                "t": _nearest_day_time(mm2.group(5), xmit_dt)}
    for key, pat in (("mbl", r"MBL\s*WND\s*(\d{5})"),
                     ("dlm", r"DLM\s*WND\s*(\d{5})"),
                     ("wl150", r"WL150\s*(\d{5})")):
        mm2 = _rem_search(pat)
        out[key] = _tt_wind(mm2.group(1), kt) if mm2 else None
    mm2 = _rem_search(r"\b(CENTER|EYEWALL\s*\d{0,3}|EYE|RAINBAND)\b")
    out["where"] = " ".join(mm2.group(1).split()) if mm2 else None

    levels = sorted(lv.values(), key=lambda r: -r["p"])
    out["levels"] = levels
    best = out["spg"] or out["rel"]
    out["lat"] = best["lat"] if best else (launch_pos[0] if launch_pos else None)
    out["lon"] = best["lon"] if best else (launch_pos[1] if launch_pos else None)
    out["time"] = (best or {}).get("t") or xmit_dt
    return out


def fetch_drops(basin, year, t0, t1):
    """All parseable dropsondes for `basin` transmitted in [t0, t1], with CCA
    corrections deduped per (callsign, mission, ob#) -- later file wins."""
    prod = BASIN_PRODUCTS[basin]["drops"]
    drops = {}
    for yr, f in _window_files(prod, year, t0, t1):
        txt = fetch_archive_text(prod, yr, f)
        if not txt:
            continue
        try:
            d = parse_temp_drop(txt, _file_stamp(f))
        except Exception as e:
            _dbg(f"drop parse failed {f}: {e}")
            continue
        if d:
            drops[(d["callsign"], d["mission"], d["ob"])] = d
    return sorted(drops.values(), key=lambda d: d["time"] or t0)


# =============================================================================
#  Mission assembly
# =============================================================================
class Mission:
    """All HDOB sets from one (callsign, mission-id) flight, stitched."""

    def __init__(self, basin, callsign, mission_id, storm):
        self.basin = basin
        self.callsign = callsign
        self.mission_id = mission_id
        self.storm = storm
        self._by_time = {}
        self.n_files = 0
        self.vdms = []
        self.drops = []

    @property
    def key(self):
        return f"{self.callsign}-{self.mission_id}"

    @property
    def slug(self):
        s = re.sub(r"[^A-Za-z0-9]+", "", self.storm) or "UNKNOWN"
        return f"{self.callsign}_{self.mission_id}_{s}"

    @property
    def storm_dir(self):
        """Per-storm output folder name: 'AL052025_ERIN' when the mission id
        carries a storm number/basin ('0905A' -> 05 A), else 'TRAINING_2026'."""
        s = re.sub(r"[^A-Za-z0-9]+", "", self.storm) or "UNKNOWN"
        yr = self.t0.year if self.t0 else datetime.now(UTC).year
        m = re.match(r"^(\d{2})([AECW])$", self.mission_id[-3:])
        if m:
            basin = {"A": "AL", "E": "EP", "C": "CP", "W": "WP"}[m.group(2)]
            return f"{basin}{m.group(1)}{yr}_{s}"
        return f"{s}_{yr}"

    def add_message(self, msg):
        self.n_files += 1
        for ob in msg["obs"]:
            self._by_time[ob["t"]] = ob                 # later file wins (corrections)

    def finalize(self):
        self.obs = [self._by_time[t] for t in sorted(self._by_time)]
        self.t0 = self.obs[0]["t"] if self.obs else None
        self.t1 = self.obs[-1]["t"] if self.obs else None

    def split_flights(self, gap_h=6.0):
        """Break this mission into separate Missions at ob gaps > gap_h.

        Storm missions carry unique incrementing ids (0102A, 0205A, ...), but
        every AF/NOAA TRAINING flight reuses the id WXWXA, so day after day of
        training stitches into one multi-day 'mission' without this."""
        if not self.obs:
            return [self]
        runs, cur = [], [self.obs[0]]
        for ob in self.obs[1:]:
            if (ob["t"] - cur[-1]["t"]).total_seconds() > gap_h * 3600.0:
                runs.append(cur)
                cur = [ob]
            else:
                cur.append(ob)
        runs.append(cur)
        if len(runs) == 1:
            return [self]
        out = []
        for run in runs:
            m = Mission(self.basin, self.callsign, self.mission_id, self.storm)
            m.n_files = self.n_files
            m._by_time = {ob["t"]: ob for ob in run}
            m.finalize()
            out.append(m)
        return out

    def arrays(self):
        """Column arrays for plotting. Times as a list of datetimes."""
        keys = ("lat", "lon", "p_stat", "ght", "p_sfc", "d_val", "temp",
                "dewp", "wdir", "wspd", "peak", "sfmr", "rain")
        a = {k: np.array([ob[k] for ob in self.obs], dtype=float) for k in keys}
        a["t"] = [ob["t"] for ob in self.obs]
        a["pos_ok"] = np.array([not ob["pos_q"] for ob in self.obs], dtype=bool)
        return a

    def stats(self):
        a = self.arrays()

        def _peak(vals):
            if not np.isfinite(vals).any():
                return None
            i = int(np.nanargmax(vals))
            return {"v": float(vals[i]), "t": a["t"][i],
                    "lat": float(a["lat"][i]), "lon": float(a["lon"][i]),
                    "p_stat": float(a["p_stat"][i])}

        def _minp():
            # Extrapolated sfc pressure is only meaningful when the aircraft
            # spends real time below 550 hPa (P-3 / C-130 storm missions). A
            # G-IV only produces it during climb-out/descent, so a sparse
            # series would "report" the landing airfield -- suppress it. The
            # takeoff/landing legs themselves are trimmed for the same reason.
            fin = np.isfinite(a["p_sfc"])
            if fin.sum() < 0.25 * max(len(self.obs), 1):
                return None
            edge = timedelta(minutes=25)
            ok = fin & np.array([(t - self.t0) > edge and (self.t1 - t) > edge
                                 for t in a["t"]])
            if not ok.any():
                ok = fin
            vals = np.where(ok, a["p_sfc"], np.nan)
            i = int(np.nanargmin(vals))
            return {"v": float(a["p_sfc"][i]), "t": a["t"][i],
                    "lat": float(a["lat"][i]), "lon": float(a["lon"][i])}

        return {"max_fl": _peak(a["wspd"]), "max_pk": _peak(a["peak"]),
                "max_sfmr": _peak(a["sfmr"]), "min_psfc": _minp(),
                "n": len(self.obs)}


# A whole-season scan (`--year 2025` with no --date) can hit 10k+ files; cap it
# to the newest slice so nobody hammers NHC by accident. --date narrows properly.
MAX_SCAN_FILES = 900

# Recon-activity thresholds for the `status` check. HDOB obs stream every ~10
# min while a plane is working (or ferrying to) a storm, so a quiet stretch of
# several cadences means the mission has almost certainly wrapped (returned to
# base) rather than merely dropped a transmission.
AIRBORNE_MAX_MIN = 30       # since last transmission -> a plane is up right NOW
RECENT_MAX_MIN = 120        # -> just landed / winding down (still worth plotting)


def collect_missions(basins, year, t0, t1, with_vdms=True):
    """Fetch + decode every HDOB in [t0, t1] for `basins`; group into Missions
    (VDMs attached by callsign+mission id). Returns missions sorted by last-ob
    time, newest last."""
    missions = {}
    for basin in basins:
        prod = BASIN_PRODUCTS[basin]['hdob']
        files = _window_files(prod, year, t0, t1)
        if len(files) > MAX_SCAN_FILES:
            _dbg(f"{BASIN_PRODUCTS[basin]['label']}: window holds {len(files)} HDOB "
                 f"files; scanning only the newest {MAX_SCAN_FILES} — narrow "
                 f"with --date YYYYMMDD for older flights")
            files = files[-MAX_SCAN_FILES:]
        _dbg(f"{BASIN_PRODUCTS[basin]['label']}: {len(files)} HDOB file(s) in window")
        for yr, f in files:
            txt = fetch_archive_text(prod, yr, f)
            if not txt:
                continue
            msg = parse_hdob_message(txt, xmit_dt=_file_stamp(f))
            if not msg:
                continue
            mkey = (basin, msg["callsign"], msg["mission"])
            mi = missions.get(mkey)
            if mi is None:
                mi = missions[mkey] = Mission(basin, msg["callsign"],
                                              msg["mission"], msg["storm"])
            if msg["storm"] and msg["storm"] != "UNKNOWN":
                mi.storm = msg["storm"]
            mi.add_message(msg)
    out = []
    for mi in missions.values():
        mi.finalize()
        if mi.obs:
            out.extend(mi.split_flights())
    out.sort(key=lambda m: m.t1)
    if with_vdms and out:
        for basin in basins:
            try:
                vdms = fetch_vdms(basin, year, t0 - timedelta(hours=3), t1 + timedelta(hours=3))
            except Exception as e:
                _dbg(f"VDM fetch failed ({e}); fixes omitted")
                vdms = []
            try:
                drops = fetch_drops(basin, year, t0 - timedelta(hours=3),
                                    t1 + timedelta(hours=3))
            except Exception as e:
                _dbg(f"dropsonde fetch failed ({e}); drops omitted")
                drops = []
            for v in vdms:
                for mi in out:
                    if mi.basin == basin and v.get("callsign") == mi.callsign \
                            and v.get("mission") == mi.mission_id \
                            and (v.get("t") is None
                                 or (mi.t0 - timedelta(hours=1) <= v["t"]
                                     <= mi.t1 + timedelta(hours=1))):
                        mi.vdms.append(v)
            for d in drops:
                for mi in out:
                    if mi.basin == basin and d["callsign"] == mi.callsign \
                            and d["mission"] == mi.mission_id \
                            and (d["time"] is None
                                 or (mi.t0 - timedelta(hours=1) <= d["time"]
                                     <= mi.t1 + timedelta(hours=1))):
                        mi.drops.append(d)
        for mi in out:
            mi.vdms.sort(key=lambda v: v["t"] or mi.t0)
            mi.drops.sort(key=lambda d: d["time"] or mi.t0)
    return out


# ATCF-ish storm queries ("AL05", "EP052026", "05E") -> mission-id storm digits
# + basin letter, so `--storm AL05` matches mission "0805A". Name substrings
# ("ERIN") match against the header storm name instead.
_BASIN_TO_LETTER = {"AL": "A", "EP": "E", "CP": "C", "WP": "W"}


def storm_matches(mission, query):
    q = str(query or "").strip().upper()
    if not q:
        return True
    if q in mission.storm or q in mission.mission_id or q == mission.callsign:
        return True
    m = re.match(r"^([A-Z]{2})(\d{2})(?:\d{4})?$", q)     # AL05 / EP052026
    if m:
        letter = _BASIN_TO_LETTER.get(m.group(1))
        return bool(letter) and mission.mission_id[-3:] == f"{m.group(2)}{letter}"
    m = re.match(r"^(\d{2})([LEC])$", q)                  # 05L / 05E style
    if m:
        letter = {"L": "A", "E": "E", "C": "C"}[m.group(2)]
        return mission.mission_id[-3:] == f"{m.group(1)}{letter}"
    return False


def _atcf_from_id(mission_id):
    """ATCF-style basin+number from a mission-id tail ('0302A' -> 'AL02', the
    '03' being the sortie sequence and '02A' the storm), or None for training /
    unnumbered flights (mission id WXWXA etc.)."""
    m = re.match(r"^(\d{2})([AECW])$", (mission_id or "")[-3:])
    if not m:
        return None
    return {"A": "AL", "E": "EP", "C": "CP", "W": "WP"}[m.group(2)] + m.group(1)


def _atcf_id(mi):
    return _atcf_from_id(mi.mission_id)


def _mission_last_activity(mi):
    """Newest time the mission emitted anything -- an HDOB ob, a vortex fix, or
    a dropsonde. A center fix or a splash can trail the final HDOB by minutes,
    so freshness has to look at all three, not just the last ob."""
    t = mi.t1
    for v in mi.vdms:
        vt = v.get("t")
        if vt and (t is None or vt > t):
            t = vt
    for d in mi.drops:
        dt = d.get("time")
        if dt and (t is None or dt > t):
            t = dt
    return t


def _fmt_since(minutes):
    """Human 'time since last transmission' for the status readout."""
    if minutes is None:
        return "unknown"
    if minutes < 90:
        return f"{minutes:.0f} min ago"
    hrs = minutes / 60.0
    if hrs < 36:
        return f"{hrs:.1f} h ago"
    return f"{hrs / 24.0:.1f} days ago"


# =============================================================================
#  Tropical Cyclone Plan of the Day (TCPOD) -- SCHEDULED recon sorties
#
#  CARCAH issues one TCPOD (PIL REPRPD) daily, valid ~11Z to 11Z next day. It
#  tasks each basin's flights in a fixed two-column layout, e.g.
#
#      1. TROPICAL DEPRESSION TWO
#         FLIGHT ONE - NOAA 43          FLIGHT TWO - TEAL 73
#         A. 22/0000Z                   A. 21/2330Z,22/0530Z   <- required fix(es)
#         B. NOAA3 0802A CYCLONE        B. AFXXX 0902A CYCLONE  <- callsign/mission/storm
#         C. 21/2100Z                   C. 21/2245Z            <- proposed takeoff
#         D. 29.2N 87.2W                D. 29.2N 87.2W         <- target coords
#         E. 21/2130Z TO 22/0230Z       E. 21/2300Z TO 22/0530Z <- on-station window
#         F. SFC TO 15,000 FT           F. ...                 <- altitude
#         G. TAIL DOPPLER RADAR         G. FIX                 <- mission/measurement
#         H. WRA ACTIVATION             H. ...                 <- remarks
#
#  The two columns are split at the offset where the *second* "FLIGHT" (and the
#  second "A."/"B."/... ) begins, which is constant within a flight-pair block.
# =============================================================================
_FLIGHT_RE = re.compile(r"FLIGHT\s+[A-Z]+")
_LETTER_RE = re.compile(r"^([A-H])\.\s*(.*)$")


def fetch_latest_tcpod(year, timeout=25):
    """Latest TCPOD raw text. NHC recon archive first (same host + immutable
    per-file cache as the obs products), Iowa State's AFOS mirror as fallback.
    Returns None if neither is reachable (scheduled section is then omitted)."""
    try:
        files = list_archive_files("REPRPD", year)
        if files:
            txt = fetch_archive_text("REPRPD", year, files[-1])
            if txt and "TCPOD" in txt:
                return txt
    except Exception as e:
        _dbg(f"TCPOD archive path failed ({e}); trying AFOS mirror")
    try:
        r = requests.get(TCPOD_IEM_URL, headers=UA, timeout=timeout)
        r.raise_for_status()
        if "TCPOD" in r.text:
            return r.text
    except Exception as e:
        _dbg(f"TCPOD AFOS mirror failed ({e})")
    return None


def _finalize_flight(fd):
    """Turn a flight's collected A-H letter values into a flat dict."""
    L = fd["letters"]
    callsign = mission = ""
    storm_toks = []
    for tok in (L.get("B", "").split()):
        if not callsign:
            callsign = tok
        elif not mission and re.match(r"^\d{3,4}[AECW]$", tok):
            mission = tok
        else:
            storm_toks.append(tok)
    return {"label": fd["label"], "tail": fd["tail"], "callsign": callsign,
            "mission": mission, "storm": " ".join(storm_toks),
            "fix": L.get("A", ""), "takeoff": L.get("C", ""),
            "coords": L.get("D", ""), "window": L.get("E", ""),
            "altitude": L.get("F", ""), "type": L.get("G", ""),
            "remarks": L.get("H", "")}


def _parse_flight_block(lines):
    """Parse the FLIGHT rows of one storm's tasking into flight dicts (reading
    order: left column then right, top block to bottom)."""
    flights, i, n = [], 0, len(lines)
    while i < n:
        pos = [m.start() for m in _FLIGHT_RE.finditer(lines[i])]
        if not pos:
            i += 1
            continue
        split = pos[1] if len(pos) >= 2 else None
        halves = ([lines[i][:split], lines[i][split:]] if split
                  else [lines[i]])
        row = []
        for h in halves:
            m = re.search(r"FLIGHT\s+([A-Z]+)\s*-\s*(.+?)\s*$", h)
            row.append({"label": f"FLIGHT {m.group(1)}",
                        "tail": m.group(2).strip(), "letters": {}}
                       if m else None)
        j = i + 1
        while j < n and not _FLIGHT_RE.search(lines[j]):
            if lines[j].strip():
                parts = ([lines[j][:split], lines[j][split:]] if split
                         else [lines[j]])
                for k, part in enumerate(parts):
                    mm = _LETTER_RE.match(part.strip())
                    if mm and k < len(row) and row[k] is not None:
                        row[k]["letters"][mm.group(1)] = mm.group(2).strip()
            j += 1
        flights += [_finalize_flight(f) for f in row if f]
        i = j
    return flights


def _parse_tcpod_section(sec):
    """One basin's requirements block -> {negative, storms[], outlook}."""
    lines = sec.splitlines()
    res = {"negative": False, "storms": [], "outlook": None}
    idxs = [k for k, ln in enumerate(lines) if re.match(r"^\s*\d+\.", ln)]
    idxs.append(len(lines))
    for a, b in zip(idxs, idxs[1:]):
        body = lines[a:b]
        label = re.sub(r"^\s*\d+\.\s*", "", body[0]).strip()
        up = label.upper()
        if up.startswith("OUTLOOK"):
            txt = " ".join(x.strip() for x in body).strip()
            res["outlook"] = re.sub(r"^\d+\.\s*(OUTLOOK[^:.]*[:.]*)?\s*", "",
                                    txt).strip()
        elif "NEGATIVE RECONNAISSANCE" in up:
            res["negative"] = True
        else:
            res["storms"].append({"name": label,
                                  "flights": _parse_flight_block(body)})
    return res


def parse_tcpod(text):
    """Decode a TCPOD into {number, valid_from/to, issued, basins{atl,epac}}."""
    joined = "\n".join(ln.rstrip() for ln in text.splitlines())
    out = {"number": None, "valid_from": None, "valid_to": None,
           "valid_month": None, "issued": None, "basins": {}}
    m = re.search(r"TCPOD NUMBER\.+\s*(\S+)", joined)
    if m:
        out["number"] = m.group(1)
    m = re.search(r"VALID\s+(\d{2}/\d{4}Z)\s+TO\s+(\d{2}/\d{4}Z)\s+"
                  r"([A-Z]+\s+\d{4})", joined)
    if m:
        out["valid_from"], out["valid_to"], out["valid_month"] = m.groups()
    m = re.search(r"^\s*(\d{3,4}\s+(?:AM|PM)\s+[A-Z]{3}\s+.+\d{4})\s*$",
                  joined, re.M)
    if m:
        out["issued"] = m.group(1).strip()

    def _at(pat):
        mm = re.search(pat, joined, re.M)
        return mm.start() if mm else None

    i_atl, i_pac = _at(r"^I\.\s+ATLANTIC"), _at(r"^II\.\s+PACIFIC")
    mm = re.search(r"^\s*\$\$", joined, re.M)
    i_end = mm.start() if mm else len(joined)
    if i_atl is not None:
        out["basins"]["atl"] = _parse_tcpod_section(
            joined[i_atl:(i_pac if i_pac is not None else i_end)])
    if i_pac is not None:
        out["basins"]["epac"] = _parse_tcpod_section(joined[i_pac:i_end])
    return out


_TCPOD_TYPE_SHORT = {"TAIL DOPPLER RADAR": "Tail Doppler radar", "FIX": "Fix",
                     "RESEARCH": "Research",
                     "SYNOPTIC SURVEILLANCE": "Synoptic surveillance",
                     "SYNOPTIC": "Synoptic surveillance"}


def _fmt_tcpod_alt(a):
    """Tasked altitude band, tidied: 'SFC TO 15,000 FT' -> 'SFC–15,000 ft'."""
    a = (a or "").strip()
    if not a:
        return ""
    a = re.sub(r"\s+TO\s+", "–", a, flags=re.I)
    return re.sub(r"\bFT\b", "ft", a, flags=re.I)


def _tcpod_flight_kind(f):
    """What KIND of scheduled sortie this is: line-G mission type + the tasked
    altitude band (line F). '700-mb fix' isn't claimable from a plan (the level
    is a range), so we show the range the aircraft is tasked to work."""
    typ = _TCPOD_TYPE_SHORT.get(f["type"].upper(),
                                f["type"].title() if f["type"] else "")
    alt = _fmt_tcpod_alt(f.get("altitude"))
    return " · ".join(x for x in (typ, alt) if x) or "recon"


# NHC's live active-storm feed. The TCPOD names a system by whatever it was at
# issuance ("TROPICAL DEPRESSION TWO") and never revises it, so the label goes
# stale the moment the storm is named or up/downgraded. This feed carries the
# CURRENT designation, keyed by ATCF id, and lets us re-title on the fly.
CURRENT_STORMS_URL = "https://www.nhc.noaa.gov/CurrentStorms.json"

# NHC classification code -> spelled-out cyclone type (for "Tropical Storm Bertha").
# NHC's CurrentStorms.json reference defines PTC as post-tropical (or remnants) and
# PC as a POTENTIAL tropical cyclone -- not the other way around. Gonzalo AL072026's
# final advisory (Post-Tropical Cyclone Gonzalo, adv 8) came through as "PTC".
_CLASSIFICATION_LONG = {
    "TD": "Tropical Depression", "TS": "Tropical Storm", "HU": "Hurricane",
    "MH": "Major Hurricane", "STD": "Subtropical Depression",
    "STS": "Subtropical Storm", "PTC": "Post-Tropical Cyclone",
    "PC": "Potential Tropical Cyclone", "PT": "Post-Tropical Cyclone",
    "RM": "Remnants of",
}


def fetch_current_storm_names(timeout=15):
    """Map ATCF id -> current NHC designation, e.g. {'AL02': 'Tropical Storm
    Bertha'}, from the live active-storms feed. Empty dict if it's unreachable
    (the caller then keeps the TCPOD's own -- possibly stale -- storm label)."""
    out = {}
    try:
        r = requests.get(CURRENT_STORMS_URL, headers=UA, timeout=timeout)
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        _dbg(f"CurrentStorms.json fetch failed ({e}); TCPOD labels kept as-is")
        return out
    for st in data.get("activeStorms", []):
        m = re.match(r"^([a-z]{2})(\d{2})\d{4}$", (st.get("id") or ""))
        if not m:
            continue
        atcf = (m.group(1) + m.group(2)).upper()            # 'al022026' -> 'AL02'
        name = (st.get("name") or "").strip()
        longcls = _CLASSIFICATION_LONG.get(
            (st.get("classification") or "").strip().upper(), "")
        disp = f"{longcls} {name}".strip() if name else longcls
        if disp and disp.upper() not in ("", "AREA OF LOW PRESSURE"):
            out[atcf] = disp
    return out


def _tcpod_summary_lines(tc, basins, current_names=None):
    """Human-readable scheduled-flight lines for the status readout.

    `current_names` (ATCF id -> live designation, from fetch_current_storm_names)
    re-titles each storm to its present name; the TCPOD's frozen label is the
    fallback when a system isn't in the live feed."""
    current_names = current_names or {}
    hdr = f"TCPOD {tc.get('number') or '?'}"
    if tc.get("valid_from"):
        hdr += f", valid {tc['valid_from']}–{tc['valid_to']}"
    out = [f"── Scheduled recon · {hdr} ──"]
    label = {"atl": "Atlantic", "epac": "E/C Pacific"}
    any_outlook = False
    for b in basins:
        sec = tc["basins"].get(b)
        if sec is None:
            out.append(f"{label[b]}: not covered in this TCPOD.")
            continue
        if not sec["storms"]:
            out.append(f"{label[b]}: negative — no sorties tasked.")
        for storm in sec["storms"]:
            atcf = next((_atcf_from_id(f["mission"]) for f in storm["flights"]
                         if _atcf_from_id(f["mission"])), None)
            base = current_names.get(atcf) if atcf else None
            name = (base or storm["name"]) + (f" ({atcf})" if atcf else "")
            out.append(f"{label[b]} — {name}:")
            for f in storm["flights"]:
                mid = " ".join(x for x in (f["callsign"], f["mission"]) if x)
                who = f["tail"] or f["callsign"] or "?"
                when = f["fix"] or f["window"] or "?"
                dep = f", dep {f['takeoff']}" if f["takeoff"] else ""
                # Lead with the KIND so it's the first thing you read.
                out.append(f"   · {who} ({mid}) — {_tcpod_flight_kind(f)}")
                out.append(f"       fix {when}{dep}")
        if sec.get("outlook"):
            any_outlook = True
            out.append(textwrap.fill(sec["outlook"], width=74,
                                     initial_indent="   Outlook: ",
                                     subsequent_indent="            "))
    # Provenance note: the "Outlook" line is quoted straight from NHC/CARCAH, so
    # it can still name a system as it stood when the plan was issued (that's why
    # it may read "Tropical Depression Two" even after the storm was named). The
    # storm headers above are re-titled to the current designation; this text is
    # not, because it's NHC's own words.
    if any_outlook:
        out.append("")
        out.append(textwrap.fill(
            '"Outlook" is quoted verbatim from the NHC/CARCAH plan and may name '
            'a system as it stood at issuance (e.g. "Tropical Depression Two").',
            width=74, initial_indent="── Note: ", subsequent_indent="   "))
    return out


# =============================================================================
#  Shared chart chrome
# =============================================================================
def frost_header(fig, title, x0=0.06, x1=0.94, band_bottom=0.945,
                 plate_h=0.046, badge_ratio=1.22):
    """Title plate + emblem + byline (tc_diagnostics' header, verbatim logic)."""
    if fb_banner.banner_enabled():
        # House header: full-bleed banner across the top of the product.
        # The legacy plate/emblem geometry args no longer apply — the
        # banner spans the image and sizes itself off the figure.
        fb_banner.draw_top_banner(fig, title)
        return

    fig_w, fig_h = fig.get_size_inches()
    badge_h = plate_h * badge_ratio
    badge_w = badge_h * fig_h / fig_w
    badge_y = band_bottom + (plate_h - badge_h) / 2.0
    icon_left = x1
    icon = resolve_badge_icon() if resolve_badge_icon else None
    if icon is not None:
        icon_left = x1 - badge_w
        iax = fig.add_axes([icon_left, badge_y, badge_w, badge_h], zorder=13)
        iax.imshow(icon, interpolation="antialiased")
        iax.axis("off"); iax.patch.set_alpha(0.0)
    n = len(title)
    ts = 16 if n <= 78 else (14 if n <= 100 else 12.5)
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
    fig.text(x0 + 0.004, band_bottom - 0.012, "created by: Evan J. Lane",
             color=BYLINE_GRAY, fontsize=8, ha="left", va="top", zorder=13)


def style_glass_legend(leg, fontsize=None):
    if leg is None:
        return
    leg.get_frame().set_facecolor(GLASS_FILL)
    leg.get_frame().set_edgecolor(GLASS_ACCENT)
    leg.get_frame().set_alpha(0.85)
    leg.get_frame().set_linewidth(1.6)
    for t in leg.get_texts():
        t.set_color("white"); t.set_fontweight("bold")
        t.set_path_effects([pe.withStroke(linewidth=1.2, foreground="black"), pe.Normal()])
        if fontsize:
            t.set_fontsize(fontsize)
    if leg.get_title():
        leg.get_title().set_color("white")
    leg.set_zorder(1000)


# Standard recon flight levels -> mission character. Calibrated on live + archive
# HDOB: the WC-130J / WP-3D fly low-level invest & fix legs at 1.5-2.5 kft
# (925-960 hPa), storm penetration at the 700-mb (~10 kft) level, and the NOAA
# G-IV flies high-altitude synoptic surveillance near FL410-450 (150-180 hPa).
# The MEDIAN flight-level pressure is the discriminator (robust to the climb-out
# and descent tails); the G-IV airframe forces "surveillance" regardless of any
# brief low pass. This says nothing about tasking specifics like Tail Doppler
# Radar vs a plain fix -- that comes from the TCPOD ('Planned' view).
def mission_is_ground_check(mi):
    """True when every good position in the ob set sits inside one ramp-sized
    box: the "mission" is an avionics ground check transmitted on deck, not a
    flight (AF304 into LOWELL on 2026-09-05 sat at Kona Intl through two whole
    HDOB sets doing exactly this -- calm winds, 25-m heights, SFMR dark).
    Position is the discriminator: a parked aircraft's met groups look like a
    perfectly plausible calm sea-level ob, but nothing airborne holds one spot
    for minutes on end -- even a holding pattern sweeps tens of km."""
    a = mi.arrays()
    ok = a["pos_ok"] & np.isfinite(a["lat"]) & np.isfinite(a["lon"])
    if not ok.any():
        return False
    lat = a["lat"][ok]
    lon = _unwrap_lon(a["lon"][ok], float(np.median(a["lon"][ok])))
    return (float(lat.max() - lat.min()) < 0.05
            and float(lon.max() - lon.min()) < 0.05)


def mission_profile(mi):
    """Classify a flown mission's KIND from airframe + median flight level.
    Returns {kind, ft, hpa, is_giv}.

    The median is taken over the ON-STATION obs where they can be identified: a
    C-130 that ferries to Hawaii at FL270 and then works the storm at 10,000 ft
    is an 850/700-mb fix mission, and a median over the whole flight calls it
    synoptic surveillance -- exactly the distinction you pick a mission by."""
    a = mi.arrays()
    air_ = aircraft_label(mi.callsign)
    if mission_is_ground_check(mi):
        pg = a["p_stat"][np.isfinite(a["p_stat"])]
        return {"kind": "Ground check", "ft": float("nan"),
                "hpa": float(np.median(pg)) if pg.size else float("nan"),
                "is_giv": "G-IV" in air_ or "Gulfstream" in air_}
    p = a["p_stat"]
    onstn = _onstation_mask(mi, np.where(a["pos_ok"], a["lat"], np.nan),
                            np.where(a["pos_ok"], a["lon"], np.nan))
    if onstn is not None and np.isfinite(p[onstn]).sum() >= 10:
        p = p[onstn]
    p = p[np.isfinite(p)]
    air = aircraft_label(mi.callsign)
    is_giv = "G-IV" in air or "Gulfstream" in air
    pmed = float(np.median(p)) if p.size else float("nan")
    ft = _pressure_alt_ft(pmed) if np.isfinite(pmed) else float("nan")
    m = re.match(r"^(\d{2})[AECW]$", mi.mission_id[-3:])
    num = int(m.group(1)) if m else None
    invest = (num is not None and num >= 90) or \
        (mi.storm or "").upper() in ("", "UNKNOWN", "INVEST")
    if is_giv or (np.isfinite(ft) and ft > 25000):
        kind = "Synoptic surveillance"
    elif not np.isfinite(ft):
        kind = "Reconnaissance"
    elif ft <= 3500:
        kind = "Low-level invest" if invest else "Low-level fix"
    elif ft <= 7500:
        kind = "850-mb fix"
    elif ft <= 20000:
        kind = "700-mb fix"
    else:
        kind = "High-level fix"
    return {"kind": kind, "ft": ft, "hpa": pmed, "is_giv": is_giv}


def _profile_level_str(prof):
    """'~2,500 ft (925 hPa)', or '~FL420' for the high-altitude G-IV."""
    ft, hpa = prof["ft"], prof["hpa"]
    if prof["kind"] == "Ground check":
        return "on deck"
    if not np.isfinite(ft):
        return "level n/a"
    if prof["is_giv"] or ft > 25000:
        return f"~FL{int(round(ft / 1000) * 10):03d}"
    return f"~{round(ft / 500) * 500:,.0f} ft ({hpa:.0f} hPa)"


def _profile_short(mi):
    """Compact 'Low-level fix · 2.5 kft' / 'Synoptic surveillance · FL420'."""
    prof = mission_profile(mi)
    if not np.isfinite(prof["ft"]):
        return prof["kind"]
    lvl = (f"FL{int(round(prof['ft'] / 1000) * 10):03d}"
           if (prof["is_giv"] or prof["ft"] > 25000)
           else f"{prof['ft'] / 1000:.1f} kft")
    return f"{prof['kind']} · {lvl}"


_PROFILE_ABBR = {"Low-level invest": "LL-invst", "Low-level fix": "low-lvl",
                 "850-mb fix": "850mb", "700-mb fix": "700mb",
                 "Synoptic surveillance": "G-IV syn", "High-level fix": "hi-lvl",
                 "Reconnaissance": "recon", "Ground check": "grd-chk"}


def _mission_subtitle(mi):
    st = mi.stats()
    span = f"{mi.t0:%d %b %H:%M}–{mi.t1:%H:%M}Z" if mi.t0.date() == mi.t1.date() \
        else f"{mi.t0:%d %b %H:%M}Z–{mi.t1:%d %b %H:%M}Z"
    bits = [aircraft_label(mi.callsign), mission_profile(mi)["kind"],
            BASIN_PRODUCTS[mi.basin]['label'], span, f"{st['n']} obs"]
    return "  ·  ".join(bits)


def mission_pick_label(mi):
    """One line describing a mission well enough to CHOOSE it: who flew, into
    what, when, what kind of pass, and how much there is to plot. On a busy day
    three or four aircraft are up at once, so `list` emits these as
    'MISSION <key>|<label>' for the GUI's mission dropdown -- edit here and the
    dropdown follows."""
    st = mi.stats()
    where = " ".join(x for x in (_atcf_id(mi), mi.storm)
                     if x and x != "UNKNOWN") or "no storm named"
    span = (f"{mi.t0:%d %b %H:%M}–{mi.t1:%H:%M}Z" if mi.t0.date() == mi.t1.date()
            else f"{mi.t0:%d %b %H:%M}–{mi.t1:%d %b %H:%M}Z")
    bits = [mi.key, where, BASIN_PRODUCTS[mi.basin]["label"], span,
            _profile_short(mi), f"{st['n']} obs"]
    if mi.vdms:
        bits.append(f"{len(mi.vdms)} fixes")
    if mi.drops:
        bits.append(f"{len(mi.drops)} drops")
    return " · ".join(bits)


def _fmt_latlon(lat, lon):
    return f"{abs(lat):.1f}°{'N' if lat >= 0 else 'S'} {abs(lon):.1f}°{'W' if lon < 0 else 'E'}"


def _mission_outdir(mi, base=OUTPUT_DIR):
    """<base>/recon/<STORM>/ -- every recon product nests under a recon child
    folder with one subfolder per storm (AL052025_ERIN, EP052026_ELIDA, ...)."""
    d = os.path.join(base, "recon", mi.storm_dir)
    os.makedirs(d, exist_ok=True)
    return d


def _stats_lines(mi):
    st = mi.stats()
    prof = mission_profile(mi)
    lines = [f"Mission       {prof['kind']}  ·  {_profile_level_str(prof)}"]
    if st["max_fl"]:
        p = st["max_fl"]
        lines.append(f"Max FL wind   {p['v']:.0f} kt   {p['t']:%H:%M}Z  {_fmt_latlon(p['lat'], p['lon'])}")
    if st["max_pk"] and st["max_fl"] and st["max_pk"]["v"] > st["max_fl"]["v"]:
        p = st["max_pk"]
        lines.append(f"Peak (10 s)   {p['v']:.0f} kt   {p['t']:%H:%M}Z")
    # No SFMR on board/working -> give the reduced-to-surface estimate so the
    # flight-level number can't be misread as a surface wind.
    if st["max_fl"] and not st["max_sfmr"]:
        fac = float(_sfc_reduction(st["max_fl"].get("p_stat", np.nan)))
        if np.isfinite(fac):
            lines.append(f"Est peak sfc ~{st['max_fl']['v'] * fac:.0f} kt   "
                         f"(FL × {fac:.2f}, no SFMR)")
    if st["max_sfmr"]:
        p = st["max_sfmr"]
        lines.append(f"Max SFMR sfc  {p['v']:.0f} kt   {p['t']:%H:%M}Z  {_fmt_latlon(p['lat'], p['lon'])}")
    if st["min_psfc"]:
        p = st["min_psfc"]
        lines.append(f"Min extrap P  {p['v']:.1f} hPa  {p['t']:%H:%M}Z  {_fmt_latlon(p['lat'], p['lon'])}")
    for v in mi.vdms[-3:]:
        if v.get("mslp") and v.get("t"):
            ex = "extrap " if v.get("extrap") else ""
            lines.append(f"Vortex fix    {v['mslp']:.0f} hPa ({ex}{v['t']:%H:%M}Z)")
    return lines


# =============================================================================
#  Product 1: flight-track map
# =============================================================================
def _unwrap_lon(lon, ref):
    return ref + ((np.asarray(lon, dtype=float) - ref + 180.0) % 360.0) - 180.0


def _onstation_mask(mi, lats, lons, keep_floor=0.92):
    """Boolean mask over the obs marking the ON-STATION part of the flight.

    The deployment leg dwarfs the pattern: a WC-130J out of Travis to a Central
    Pacific storm burns 2,000 km getting there, and a window drawn around every
    ob squeezes the eyewall passes -- the reason you opened the map -- into one
    corner. The tasked work is where the sondes went in and where the center got
    fixed, so take the envelope of those points, keep the obs inside it, and let
    the transit run off the frame.

    None when there is nothing to trim: too few work points to define an
    envelope (a fix-and-go, a training sortie), or a flight already spent almost
    entirely on station -- in which case the caller frames on everything, as it
    always did."""
    wl, wo = [], []
    for pt in list(mi.vdms) + list(mi.drops):
        lat, lon = pt.get("lat"), pt.get("lon")
        if lat is not None and lon is not None:
            wl.append(float(lat)); wo.append(float(lon))
    if len(wl) < 2:
        return None
    ref = float(np.median(wo))
    wo_u = _unwrap_lon(np.asarray(wo, dtype=float), ref)
    lon_u = _unwrap_lon(lons, ref)
    y0, y1 = float(np.min(wl)), float(np.max(wl))
    x0, x1 = float(np.min(wo_u)), float(np.max(wo_u))
    # Margin holds the turns off each end of a pattern leg; the floor covers the
    # fix mission whose sondes all splash within a few miles of each other.
    my = max(0.85, 0.20 * (y1 - y0))
    mx = max(0.85, 0.20 * (x1 - x0))
    inside = ((lats >= y0 - my) & (lats <= y1 + my)
              & (lon_u >= x0 - mx) & (lon_u <= x1 + mx))
    if inside.sum() < 2 or inside.sum() >= keep_floor * len(lats):
        return None
    return inside


def _map_extent(lats, lons, frame=None):
    """([x0, x1, y0, y1], lon_unwrapped, ref) with lon unwrapped around the
    track median; padded, near-square-ish, clamped to sane spans.

    `frame` is an optional boolean mask choosing the obs the WINDOW is drawn
    around. The unwrapped longitudes come back for every ob either way, so the
    full track still plots -- it just runs off the edge."""
    sel = np.ones(np.shape(lons), bool) if frame is None else np.asarray(frame, bool)
    if sel.sum() < 2:
        sel = np.ones(np.shape(lons), bool)
    ref = float(np.nanmedian(np.asarray(lons)[sel]))
    lon_u = _unwrap_lon(lons, ref)
    x0, x1 = float(np.nanmin(lon_u[sel])), float(np.nanmax(lon_u[sel]))
    y0, y1 = float(np.nanmin(lats[sel])), float(np.nanmax(lats[sel]))
    pad_x = max(0.55, 0.10 * (x1 - x0))
    pad_y = max(0.55, 0.10 * (y1 - y0))
    x0 -= pad_x; x1 += pad_x; y0 -= pad_y; y1 += pad_y
    # enforce span floors and a display aspect between 1.05 and 1.75
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    span_x = max(x1 - x0, 4.5)
    span_y = max(y1 - y0, 3.5)
    aspect = span_x / span_y
    if aspect < 1.05:
        span_x = span_y * 1.05
    elif aspect > 1.75:
        span_y = span_x / 1.75
    return ([cx - span_x / 2, cx + span_x / 2, cy - span_y / 2, cy + span_y / 2],
            lon_u, ref)


def plot_recon_map(mi, out_dir=OUTPUT_DIR, full_track=False):
    """Storm-centered flight-track map: ghost track + FL wind barbs + SFMR dots
    on the Saffir-Simpson scale, VDM 'L' fixes, glass header/legend/stats.

    The window is drawn around the tasked pattern, not the whole flight, so a
    long deployment leg doesn't shrink the storm to a corner; full_track=True
    frames every ob instead."""
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature

    a = mi.arrays()
    ok = a["pos_ok"] & np.isfinite(a["lat"]) & np.isfinite(a["lon"])
    if ok.sum() < 2:
        _dbg(f"{mi.key}: no plottable positions; skipping map")
        return None
    lats, lons = a["lat"][ok], a["lon"][ok]
    wspd, wdir = a["wspd"][ok], a["wdir"][ok]
    sfmr = a["sfmr"][ok]
    times = [t for t, k in zip(a["t"], ok) if k]

    onstn = None if full_track else _onstation_mask(mi, lats, lons)
    if onstn is not None:
        w = np.where(onstn)[0]
        i0, i1 = int(w[0]), int(w[-1])
        _dbg(f"{mi.key}: framing on the tasked pattern — {onstn.sum()} of "
             f"{len(lats)} obs, on station {times[i0]:%H:%M}Z–{times[i1]:%H:%M}Z")
    extent, lon_u, lon_ref = _map_extent(lats, lons, frame=onstn)
    cross_dateline = extent[0] < -180.0 or extent[1] > 180.0
    proj = ccrs.PlateCarree(central_longitude=(180.0 if cross_dateline else 0.0))
    data_crs = ccrs.PlateCarree()
    if cross_dateline:
        extent = [extent[0] - 180.0, extent[1] - 180.0, extent[2], extent[3]]
    lon_plot = lon_u                                      # data coords stay true

    # --- figure sized from the window aspect (tc_shear_closeup layout) ---
    fig_width = 15.0
    left_in, right_in, top_in, bot_in = 0.5, 0.5, 1.55, 1.15
    ax_w_in = fig_width - left_in - right_in
    map_aspect = (extent[1] - extent[0]) / (extent[3] - extent[2])
    ax_h_in = ax_w_in / map_aspect
    fig_height = ax_h_in + top_in + bot_in
    if fig_height > 14.0:                                 # cap silly-tall figures
        scale = 14.0 / fig_height
        fig_width *= scale; fig_height = 14.0
        left_in *= scale; right_in *= scale
        ax_w_in = fig_width - left_in - right_in
        ax_h_in = ax_w_in / map_aspect
    fig = plt.figure(figsize=(fig_width, fig_height), facecolor=FIG_BG_COLOR)
    ax_x0, ax_y0 = left_in / fig_width, bot_in / fig_height
    ax_w, ax_h = ax_w_in / fig_width, ax_h_in / fig_height
    ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=proj)
    ax.set_facecolor(AXES_BG_COLOR)
    ax.set_extent(extent, crs=proj)

    try:
        ax.add_feature(cfeature.OCEAN.with_scale("50m"), facecolor=AXES_BG_COLOR,
                       edgecolor="none", zorder=0.4)
        ax.add_feature(cfeature.LAND.with_scale("50m"), facecolor="#3A3A3A",
                       edgecolor="none", zorder=0.5)
    except Exception:
        fb_softfail.note_current('map feature (recon map)')
    ax.add_feature(cfeature.COASTLINE.with_scale("10m"), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=2)
    ax.add_feature(cfeature.BORDERS.with_scale("10m"), linewidth=0.9,
                   edgecolor=GLASS_ACCENT, alpha=0.9, zorder=2)
    ax.add_feature(cfeature.STATES.with_scale("10m"), linewidth=0.6,
                   edgecolor=GLASS_ACCENT, alpha=0.8, zorder=2)
    gl = ax.gridlines(draw_labels=True, alpha=0.45, color="#8FA6FF",
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {"size": 10, "color": "white", "path_effects": TEXT_OUTLINE}
    gl.ylabel_style = {"size": 10, "color": "white", "path_effects": TEXT_OUTLINE}

    cmap, norm = wind_cmap()

    # Ghost flight track (chronological). Out-and-back flights start and end at
    # the same base, so dodge the two labels apart when the endpoints are close.
    ax.plot(lon_plot, lats, transform=data_crs, color="#C8D2DC", lw=1.1,
            alpha=0.75, zorder=4.4, path_effects=LINE_OUTLINE)
    close_ends = (abs(lon_plot[0] - lon_plot[-1]) < 0.6
                  and abs(lats[0] - lats[-1]) < 0.6)

    def _framed(i):
        """Is ob `i` inside the map window? Text isn't clipped to the axes, so an
        off-frame label would otherwise be drawn out in the figure margin."""
        if cross_dateline:            # extent is shifted, lon_plot is not
            return True
        return (extent[0] <= lon_plot[i] <= extent[1]
                and extent[2] <= lats[i] <= extent[3])

    if _framed(0):
        ax.text(lon_plot[0], lats[0], f"  start {times[0]:%H:%M}Z", transform=data_crs,
                color="#C8D2DC", fontsize=8, fontweight="bold",
                va="bottom" if close_ends else "center",
                zorder=6.5, path_effects=TEXT_OUTLINE)
    if _framed(len(lats) - 1):
        ax.text(lon_plot[-1], lats[-1] - (0.12 if close_ends else 0.0),
                f"  end {times[-1]:%H:%M}Z", transform=data_crs,
                color="#C8D2DC", fontsize=8, fontweight="bold",
                va="top" if close_ends else "center",
                zorder=6.5, path_effects=TEXT_OUTLINE)
    # Take-off and recovery sit off the frame on a deployed sortie, and their
    # labels go with them. Time the pattern instead — when the aircraft reached
    # the work area and when it left is the useful pair, and it accounts for the
    # track running off the edge.
    if onstn is not None:
        if i0 > 0:
            ax.text(lon_plot[i0], lats[i0], f"  on station {times[i0]:%H:%M}Z",
                    transform=data_crs, color="#C8D2DC", fontsize=8,
                    fontweight="bold", va="center", zorder=6.5,
                    path_effects=TEXT_OUTLINE)
        if i1 < len(lats) - 1:
            ax.text(lon_plot[i1], lats[i1], f"  off station {times[i1]:%H:%M}Z",
                    transform=data_crs, color="#C8D2DC", fontsize=8,
                    fontweight="bold", va="center", zorder=6.5,
                    path_effects=TEXT_OUTLINE)

    # Home base (take-off/recovery reference) -- gold airfield star, only when it
    # falls inside the current map window (a distant-Atlantic storm frames well
    # away from Keesler/Lakeland, so it is simply omitted there).
    drew_base = False
    base = mission_home_base(mi.callsign)
    if base is not None and not cross_dateline:
        bx = float(_unwrap_lon(base["lon"], lon_ref))
        if extent[0] <= bx <= extent[1] and extent[2] <= base["lat"] <= extent[3]:
            ax.scatter(bx, base["lat"], marker="*", s=340, facecolor="#FFD700",
                       edgecolor="black", linewidths=1.3, transform=data_crs,
                       zorder=8.5)
            ax.text(bx, base["lat"] - 0.22, f"{base['name']} ({base['icao']})",
                    transform=data_crs, color="#FFD700", fontsize=8.5,
                    fontweight="bold", ha="center", va="top", zorder=8.5,
                    path_effects=TEXT_OUTLINE)
            drew_base = True

    # SFMR surface-wind dots at every ob that has one.
    sf_ok = np.isfinite(sfmr)
    if sf_ok.any():
        ax.scatter(lon_plot[sf_ok], lats[sf_ok], c=sfmr[sf_ok], cmap=cmap, norm=norm,
                   s=15, marker="o", edgecolors="black", linewidths=0.3,
                   transform=data_crs, zorder=4.8)

    # Flight-level wind barbs, subsampled to stay readable.
    wb_ok = np.isfinite(wspd) & np.isfinite(wdir)
    n_barbs = int(wb_ok.sum())
    if n_barbs:
        idx = np.where(wb_ok)[0][:: max(1, n_barbs // 95)]
        th = np.deg2rad(wdir[idx])
        u = -wspd[idx] * np.sin(th)
        v = -wspd[idx] * np.cos(th)
        bb = ax.barbs(lon_plot[idx], lats[idx], u, v, wspd[idx], cmap=cmap, norm=norm,
                      length=5.6, linewidth=1.15, transform=data_crs, zorder=5.2,
                      sizes=dict(emptybarb=0.20))
        try:
            bb.set_path_effects([pe.withStroke(linewidth=2.2, foreground="black"),
                                 pe.Normal()])
        except Exception:
            pass
    else:
        _dbg(f"{mi.key}: no finite flight-level winds (all /-filled or QC'd)")

    # Dropsonde splash points: small white sonde triangles + ob numbers.
    for d in mi.drops:
        if d.get("lat") is None or d.get("lon") is None:
            continue
        dx = float(_unwrap_lon(d["lon"], lon_ref))
        ax.scatter(dx, d["lat"], marker="v", s=52, facecolor="white",
                   edgecolor="black", linewidths=0.9, transform=data_crs,
                   zorder=6.2)
        ax.text(dx + 0.06, d["lat"] + 0.06, f"{d['ob']:02d}", transform=data_crs,
                color="white", fontsize=6.5, fontweight="bold", ha="left",
                va="bottom", zorder=6.3, path_effects=TEXT_OUTLINE)

    # Vortex fixes: white 'L' + time/pressure tag (lon in the track's frame).
    for v in mi.vdms:
        if v.get("lat") is None or v.get("lon") is None:
            continue
        vx = float(_unwrap_lon(v["lon"], lon_ref))
        ax.text(vx, v["lat"], "L", transform=data_crs, color="white", fontsize=22,
                fontweight="bold", ha="center", va="center", zorder=7,
                path_effects=[pe.withStroke(linewidth=3.5, foreground="black"), pe.Normal()])
        tag = []
        if v.get("t"):
            tag.append(f"{v['t']:%H:%M}Z")
        if v.get("mslp"):
            tag.append(f"{v['mslp']:.0f} hPa" + ("*" if v.get("extrap") else ""))
        if tag:
            ax.text(vx, v["lat"] - 0.22, "\n".join(tag), transform=data_crs,
                    color="white", fontsize=7.5, fontweight="bold", ha="center",
                    va="top", zorder=7, path_effects=TEXT_OUTLINE)

    # Cyan frame hugging the map.
    mx0, mx1 = ax.get_xlim(); my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                           fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- header plate (figure-top anchored, like the shear close-up) ---
    _gap_in, _plate_h_in = 0.14, 0.95
    plate_top = 1.0 - _gap_in / fig_height
    plate_bot = 1.0 - (_gap_in + _plate_h_in) / fig_height
    title_y = 0.5 * (plate_top + plate_bot)
    # The plate, its two rows and the emblem are the LEGACY header: lifted
    # and replaced by the house header below, exactly as the shear close-up
    # this layout was copied from does. Without the swap this was the one
    # tropical chart still wearing the old glass plate in the minimal look,
    # and the only one with no "Chart by Evan J. Lane · FROSTBYTE" up top
    # (Evan, 2026-09-22: "double check now for the rest").
    _hdr_mark = fb_banner.mark(fig)
    fig.add_artist(FancyBboxPatch((ax_x0 - 0.006, plate_bot), 0.62, plate_top - plate_bot,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT,
                   linewidth=2.0, zorder=8, mutation_aspect=0.5))
    storm_disp = mi.storm.title() if mi.storm else "Unknown"
    _title = (f"Hurricane Hunter Recon — {storm_disp}  ·  "
              f"{mi.callsign} mission {mi.mission_id}")
    _sub = _mission_subtitle(mi)
    fig.text(ax_x0 + 0.005, title_y + 0.21 / fig_height, _title,
             fontsize=14.5, fontweight="bold", color="white", va="center", ha="left",
             path_effects=TEXT_OUTLINE, zorder=9)
    fig.text(ax_x0 + 0.005, title_y - 0.28 / fig_height, _sub,
             fontsize=11, fontweight="bold", color=GLASS_ACCENT, va="center",
             ha="left", path_effects=TEXT_OUTLINE, zorder=9)

    # Badge (emblem) top-right; graceful skip if the asset is missing.
    badge_left = ax_x0 + ax_w
    try:
        from tropical_outlook_wpac import draw_frostbyte_icon, BADGE_SIZE
        bsz = min(BADGE_SIZE, 1.05 / fig_height)
        got = draw_frostbyte_icon(fig, ax_x0 + ax_w, plate_top - bsz, bsz)
        if got is not None:
            badge_left = got
    except Exception:
        pass
    # byline=None: this family keeps its credit line at the bottom.
    fb_banner.replace_legacy_header(fig, _title, _sub, marker=_hdr_mark,
                                    byline=None)

    # Legend under the badge -- only what this mission actually drew.
    # The track label carries the framing: on a deployed sortie the grey line
    # leaves the frame, and the legend is where a reader asks what it is.
    handles = [Line2D([0], [0], color="#C8D2DC", lw=1.1,
                      label=("Flight track (transit runs off-frame)"
                             if onstn is not None else "Flight track"))]
    if n_barbs:
        handles.append(Line2D([0], [0], color="#00FA9A", lw=1.6, marker=(2, 0, -55),
                              markersize=9, markeredgewidth=1.6,
                              label="FL wind barbs (colored by kt)"))
    if sf_ok.any():
        handles.append(Line2D([0], [0], color="white", lw=0, marker="o",
                              markerfacecolor="#00FA9A", markeredgecolor="black",
                              markersize=6, label="SFMR sfc wind (kt)"))
    if any(v.get("lat") is not None and v.get("lon") is not None for v in mi.vdms):
        # Upright roman L (mathtext "$L$" is italic with an oversized bbox that
        # drooped into the home-base star below it).
        handles.append(Line2D([0], [0], color="white", lw=0, marker=r"$\mathrm{L}$",
                              markersize=9, label="Vortex fix (VDM)"))
    if any(d.get("lat") is not None for d in mi.drops):
        handles.append(Line2D([0], [0], color="white", lw=0, marker="v",
                              markerfacecolor="white", markeredgecolor="black",
                              markersize=7, label="Dropsonde splash"))
    if drew_base:
        handles.append(Line2D([0], [0], color="white", lw=0, marker="*",
                              markerfacecolor="#FFD700", markeredgecolor="black",
                              markersize=11, label=f"Home base ({base['icao']})"))
    leg = ax.legend(handles=handles, loc="upper right",
                    bbox_to_anchor=((0.995, 0.995) if fb_banner.banner_enabled() else (badge_left - 0.010, plate_top)),
                    bbox_transform=(ax.transAxes if fb_banner.banner_enabled() else fig.transFigure), fontsize=8,
                    facecolor=GLASS_FILL, framealpha=0.82, edgecolor=GLASS_ACCENT,
                    fancybox=True, labelspacing=0.55, borderpad=0.55,
                    handletextpad=0.5, handlelength=1.1)
    style_glass_legend(leg)

    # Stats panel, bottom-right inside the map.
    lines = _stats_lines(mi)
    if not n_barbs:
        lines.append("FL winds not transmitted (synoptic mission)")
    if lines:
        ax.text(0.988, 0.02, "\n".join(lines), transform=ax.transAxes, ha="right",
                va="bottom", fontsize=8.6, fontweight="bold", color="white",
                family="DejaVu Sans Mono", zorder=9, path_effects=TEXT_OUTLINE,
                bbox=dict(boxstyle="round,pad=0.45", facecolor=GLASS_FILL,
                          alpha=0.80, edgecolor=GLASS_ACCENT, linewidth=1.4))

    # Wind colorbar along the bottom margin with category labels above it.
    _draw_wind_colorbar(fig, left_in, 0.50, 5.6, 0.18,
                        "Wind speed (kt) — FL barbs & SFMR surface dots")

    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             "Data: NOAA / USAF 53rd WRS aircraft reconnaissance — "
             "High-Density Obs (HDOB) & Vortex Data Messages via NHC / IEM",
             ha="right", va="bottom", fontsize=8.5, color=BYLINE_GRAY)
    # The broadcast plate's only credit (it is drawn byline=None). The
    # minimal look's header row already says "Chart by Evan J. Lane ·
    # FROSTBYTE", so there this was the credit twice (Evan, 2026-09-22).
    if not fb_banner.lite():
        fig.text(ax_x0 + ax_w, 0.03 / fig_height, "created by: Evan J. Lane",
                 ha="right", va="bottom", fontsize=7.5, color=BYLINE_GRAY)

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)   # map = margins only
    if draw_map_watermark:
        try:
            draw_map_watermark(ax)
        except Exception:
            pass
    out = os.path.join(_mission_outdir(mi, out_dir),
                       f"recon_map_{mi.slug}_{mi.t1:%Y%m%d_%H%M}Z.png")
    fig.savefig(out, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Generated {out}")
    return out


def _draw_wind_colorbar(fig, x_in, y_in, w_in, h_in, label):
    """The house wind colorbar (Saffir-Simpson bins, category names above it)
    at an inch-anchored slot along the bottom margin. Shared by the track map
    and the close-in so the two read off one key."""
    fig_width, fig_height = fig.get_size_inches()
    cmap, norm = wind_cmap()
    cax = fig.add_axes([x_in / fig_width, y_in / fig_height,
                        w_in / fig_width, h_in / fig_height])
    sm = plt.cm.ScalarMappable(cmap=cmap, norm=norm)
    cb = fig.colorbar(sm, cax=cax, orientation="horizontal", extend="max",
                      extendfrac=0.05)
    cb.set_ticks(WIND_BOUNDS)
    cb.set_ticklabels([f"{b:g}" for b in WIND_BOUNDS])
    cb.ax.tick_params(colors="white", labelsize=9, length=3)
    for t in cb.ax.get_xticklabels():
        t.set_fontweight("bold"); t.set_path_effects(LINE_OUTLINE)
    cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(1.4)
    cax.set_xlabel(label, fontsize=9.5, fontweight="bold", color=GLASS_ACCENT,
                   labelpad=4)
    cax.xaxis.label.set_path_effects(TEXT_OUTLINE)
    nb = len(WIND_COLORS)
    for i, lab in enumerate(WIND_LABELS):
        if not lab:
            continue
        fig.text((x_in + w_in * (i + 0.5) / nb) / fig_width,
                 (y_in + h_in + 0.09) / fig_height, lab, ha="center",
                 va="bottom", fontsize=8, fontweight="bold", color=WIND_COLORS[i],
                 path_effects=LINE_OUTLINE)
    return cax


# =============================================================================
#  Product 1b: close-in of the aircraft's recent observations
# =============================================================================
# The track map answers "what did the whole flight see"; this answers "what is
# the aircraft looking at RIGHT NOW". A window a few tenths of a degree across
# holds the last CLOSEUP_MINUTES of obs, a barb every minute (the full map keeps
# one in ten), and each barb carries its extrapolated surface pressure -- the
# number that falls, bottoms out and rises again as the plane crosses the eye.
# The lowest pressure in the window is boxed in red: on a P-3 that box is the
# center crossing, minutes before the vortex message is composed. A strip chart
# under the map runs the same half hour as wind and pressure against time, so
# the RATE of the fall is visible and not just the labels.
CLOSEUP_MINUTES = 30
CLOSEUP_MAX_BARBS = 32          # ~one a minute over a 30-min window of 30-s obs
CLOSEUP_FLOOR_DEG = 0.35        # narrowest window; a P-3 covers ~1.7° in 30 min


def _bearing_deg(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing, degrees true, from point 1 to point 2."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def _gc_nmi(lat1, lon1, lat2, lon2):
    """Great-circle distance in nautical miles."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    h = (math.sin((p2 - p1) / 2.0) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(dl / 2.0) ** 2)
    return 2.0 * 3440.065 * math.asin(min(1.0, math.sqrt(h)))


def _closeup_window(mi, minutes=CLOSEUP_MINUTES):
    """Pick the obs of the close-in.

    Returns {"idx": indices into mi.obs, "left_station": bool} or
    {"why": reason}. The window is the last `minutes` of position-good obs
    ending at the newest ob -- or, once the aircraft has left station, at its
    last on-station ob, so an archived flight shows its final pass and not the
    descent into base. A ground check has nothing to close in on."""
    a = mi.arrays()
    ok = a["pos_ok"] & np.isfinite(a["lat"]) & np.isfinite(a["lon"])
    if ok.sum() < 3:
        return {"why": "has too few positioned obs for a close-in"}
    if mission_is_ground_check(mi):
        return {"why": "is a ground check on deck, nothing to close in on"}
    good = np.where(ok)[0]
    onstn = _onstation_mask(mi, a["lat"][ok], a["lon"][ok])
    end = int(good[-1])
    left_station = False
    if onstn is not None and not onstn[-1]:
        end = int(good[np.where(onstn)[0][-1]])
        left_station = True
    t_end = a["t"][end]
    t_start = t_end - timedelta(minutes=minutes)
    idx = np.array([i for i in good if t_start <= a["t"][i] <= t_end], dtype=int)
    if len(idx) < 3:
        return {"why": f"has too few obs in its last {minutes} min"}
    return {"idx": idx, "left_station": left_station}


def _closeup_extent(lats, lons, floor_deg=CLOSEUP_FLOOR_DEG):
    """([x0, x1, y0, y1], lon_unwrapped, ref) hugging the window's obs: 14 %
    padding, a span floor for a plane that has barely moved, and a display
    aspect held between 0.75 and 1.25 so the frame stays near-square."""
    ref = float(np.median(lons))
    lon_u = _unwrap_lon(lons, ref)
    x0, x1 = float(lon_u.min()), float(lon_u.max())
    y0, y1 = float(lats.min()), float(lats.max())
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    sx = max((x1 - x0) * 1.28, floor_deg)
    sy = max((y1 - y0) * 1.28, floor_deg)
    asp = sx / sy
    if asp < 0.75:
        sx = sy * 0.75
    elif asp > 1.25:
        sy = sx / 1.25
    return ([cx - sx / 2, cx + sx / 2, cy - sy / 2, cy + sy / 2], lon_u, ref)


def _local_heading(lats, lons, i, reach=2):
    """Degrees true the track is running at ob i, from its neighbors."""
    j0, j1 = max(0, i - reach), min(len(lats) - 1, i + reach)
    if j1 == j0:
        return float("nan")
    return _bearing_deg(lats[j0], lons[j0], lats[j1], lons[j1])


def plot_recon_closeup(mi, out_dir=OUTPUT_DIR, minutes=CLOSEUP_MINUTES):
    """Close-in of the aircraft's last `minutes` of obs: every-minute FL wind
    barbs on the Saffir-Simpson scale, each tagged with its extrapolated
    surface pressure (D-value above 550 hPa), the lowest pressure boxed red,
    the peak wind called out, SFMR dots, 5-min time ticks along the track, the
    aircraft's position + heading + ground speed, fixes and sondes that fall in
    the frame, a 10 n mi scale bar, and a wind/pressure strip chart of the same
    window under the map."""
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature

    win = _closeup_window(mi, minutes)
    if "idx" not in win:
        _dbg(f"{mi.key}: {win['why']}; skipping close-in")
        return None
    idx = win["idx"]
    a = mi.arrays()
    lats = a["lat"][idx]; lons = a["lon"][idx]
    wspd, wdir = a["wspd"][idx], a["wdir"][idx]
    peak, sfmr = a["peak"][idx], a["sfmr"][idx]
    p_sfc, d_val, p_stat = a["p_sfc"][idx], a["d_val"][idx], a["p_stat"][idx]
    times = [a["t"][i] for i in idx]
    t0w, t1w = times[0], times[-1]
    n = len(idx)
    _dbg(f"{mi.key}: close-in on {n} obs {t0w:%H:%M}Z–{t1w:%H:%M:%S}Z"
         + (" (aircraft has left station; final pass)" if win["left_station"] else ""))

    # What the labels say. Below the 550-hPa surface the XXXX group is the
    # extrapolated surface pressure; above it (G-IV, ferry) it is the D-value.
    # One mode per chart, decided by which the window mostly carries.
    n_p, n_d = int(np.isfinite(p_sfc).sum()), int(np.isfinite(d_val).sum())
    if n_p >= max(3, n // 2):
        lab_mode, lab_vals = "mslp", p_sfc
    elif n_d >= 3:
        lab_mode, lab_vals = "dval", d_val
    else:
        lab_mode, lab_vals = None, np.full(n, np.nan)

    extent, lon_u, lon_ref = _closeup_extent(lats, lons)
    cross_dateline = extent[0] < -180.0 or extent[1] > 180.0
    proj = ccrs.PlateCarree(central_longitude=(180.0 if cross_dateline else 0.0))
    data_crs = ccrs.PlateCarree()
    if cross_dateline:
        extent = [extent[0] - 180.0, extent[1] - 180.0, extent[2], extent[3]]
    span_x, span_y = extent[1] - extent[0], extent[3] - extent[2]

    # --- figure: map on top, strip chart under it, key along the bottom ---
    fig_width = 12.0
    left_in, right_in, top_in = 0.55, 0.55, 1.55
    strip_h_in, strip_gap_in, bot_in = 2.05, 0.62, 1.15
    ax_w_in = fig_width - left_in - right_in
    ax_h_in = ax_w_in / (span_x / span_y)
    fig_height = top_in + ax_h_in + strip_gap_in + strip_h_in + bot_in
    if fig_height > 17.0:
        scale = (17.0 - top_in - strip_gap_in - strip_h_in - bot_in) / ax_h_in
        ax_h_in *= scale; ax_w_in *= scale
        left_in = right_in = (fig_width - ax_w_in) / 2.0
        fig_height = 17.0
    fig = plt.figure(figsize=(fig_width, fig_height), facecolor=FIG_BG_COLOR)
    ax_x0 = left_in / fig_width
    ax_y0 = (bot_in + strip_h_in + strip_gap_in) / fig_height
    ax_w, ax_h = ax_w_in / fig_width, ax_h_in / fig_height
    ax = fig.add_axes([ax_x0, ax_y0, ax_w, ax_h], projection=proj)
    ax.set_facecolor(AXES_BG_COLOR)
    ax.set_extent(extent, crs=proj)

    try:
        ax.add_feature(cfeature.OCEAN.with_scale("10m"), facecolor=AXES_BG_COLOR,
                       edgecolor="none", zorder=0.4)
        ax.add_feature(cfeature.LAND.with_scale("10m"), facecolor="#3A3A3A",
                       edgecolor="none", zorder=0.5)
    except Exception:
        fb_softfail.note_current('map feature (recon close-in)')
    ax.add_feature(cfeature.COASTLINE.with_scale("10m"), linewidth=1.2,
                   edgecolor=GLASS_ACCENT, zorder=2)
    gl = ax.gridlines(draw_labels=True, alpha=0.45, color="#8FA6FF",
                      linestyle=(0, (4, 4)), linewidth=0.6, zorder=3,
                      path_effects=LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {"size": 10, "color": "white", "path_effects": TEXT_OUTLINE}
    gl.ylabel_style = {"size": 10, "color": "white", "path_effects": TEXT_OUTLINE}

    cmap, norm = wind_cmap()

    # The track through the window, plus a faint tail of where the aircraft
    # came from, so the first barb doesn't float in from nowhere.
    ax.plot(lon_u, lats, transform=data_crs, color="#C8D2DC", lw=1.3,
            alpha=0.8, zorder=4.4, path_effects=LINE_OUTLINE)
    tail = np.arange(max(0, idx[0] - 60), idx[0] + 1)
    tail = tail[a["pos_ok"][tail] & np.isfinite(a["lat"][tail])]
    if len(tail) > 1:
        ax.plot(_unwrap_lon(a["lon"][tail], lon_ref), a["lat"][tail],
                transform=data_crs, color="#C8D2DC", lw=1.0, alpha=0.3,
                linestyle=(0, (3, 3)), zorder=4.3)

    # Label geometry: pressure on the LEFT of the direction of travel, time
    # ticks on the RIGHT, both offset a fixed fraction of the frame.
    off = 0.040 * span_x
    headings = np.array([_local_heading(lats, lon_u, i) for i in range(n)])

    # Label ledger. Where the aircraft slows and turns in the eye, one-minute
    # obs sit a few pixels apart and their tags would print over each other;
    # a tag is skipped when it would land on one already placed. The order of
    # placement below is the order of importance.
    placed = []

    def _claim(x, y, w=0.036, h=0.013):
        fx = (x - extent[0]) / span_x if not cross_dateline else 0.5
        fy = (y - extent[2]) / span_y
        for px_, py_, pw_, ph_ in placed:
            if abs(fx - px_) < (w + pw_) / 2.0 and abs(fy - py_) < (h + ph_) / 2.0:
                return False
        placed.append((fx, fy, w, h))
        return True

    def _perp_left(i, k=1.0):
        h = headings[i]
        if not np.isfinite(h):
            return -off * k, 0.0
        r = math.radians(h)
        return -math.cos(r) * off * k, math.sin(r) * off * k

    # SFMR surface-wind dots at every ob that has one.
    sf_ok = np.isfinite(sfmr)
    if sf_ok.any():
        ax.scatter(lon_u[sf_ok], lats[sf_ok], c=sfmr[sf_ok], cmap=cmap, norm=norm,
                   s=22, marker="o", edgecolors="black", linewidths=0.4,
                   transform=data_crs, zorder=4.8)

    # Barbs about once a minute; the lowest-pressure and peak-wind obs are
    # always among them so their call-outs sit on a barb.
    wb_ok = np.isfinite(wspd) & np.isfinite(wdir)
    n_barbs = int(wb_ok.sum())
    i_minp = int(np.nanargmin(lab_vals)) if (lab_mode == "mslp" and np.isfinite(lab_vals).any()) else None
    i_maxw = int(np.nanargmax(wspd)) if np.isfinite(wspd).any() else None
    if n_barbs:
        step = max(1, int(math.ceil(n_barbs / CLOSEUP_MAX_BARBS)))
        sel = set(np.where(wb_ok)[0][::step].tolist())
        for i in (i_minp, i_maxw, n - 1):
            if i is not None and wb_ok[i]:
                sel.add(i)
        bi = np.array(sorted(sel), dtype=int)
        th = np.deg2rad(wdir[bi])
        u = -wspd[bi] * np.sin(th)
        v = -wspd[bi] * np.cos(th)
        bb = ax.barbs(lon_u[bi], lats[bi], u, v, wspd[bi], cmap=cmap, norm=norm,
                      length=6.4, linewidth=1.3, transform=data_crs, zorder=5.2,
                      sizes=dict(emptybarb=0.20))
        try:
            bb.set_path_effects([pe.withStroke(linewidth=2.4, foreground="black"),
                                 pe.Normal()])
        except Exception:
            pass
    else:
        bi = np.array([], dtype=int)
        _dbg(f"{mi.key}: no finite flight-level winds in the close-in window")

    # Pressure / D-value labels on the labeled obs.
    lab_idx = set(bi.tolist())
    if i_minp is not None:
        lab_idx.add(i_minp)
    if lab_mode:
        order = ([i_minp] if i_minp is not None else []) + \
            [i for i in sorted(lab_idx) if i != i_minp]
        for i in order:
            if not np.isfinite(lab_vals[i]):
                continue
            dx, dy = _perp_left(i)
            txt = (f"{lab_vals[i]:.1f}" if lab_mode == "mslp"
                   else f"D{lab_vals[i]:+.0f}")
            if i == i_minp:
                _claim(lon_u[i] + dx, lats[i] + dy, w=0.05, h=0.02)
                ax.text(lon_u[i] + dx, lats[i] + dy, txt, transform=data_crs,
                        color="white", fontsize=9.5, fontweight="bold",
                        ha="center", va="center", zorder=7.2,
                        path_effects=TEXT_OUTLINE,
                        bbox=dict(boxstyle="round,pad=0.28", facecolor=GLASS_FILL,
                                  alpha=0.9, edgecolor="#FF3B3B", linewidth=1.8))
                ax.scatter(lon_u[i], lats[i], s=150, facecolor="none",
                           edgecolor="#FF3B3B", linewidths=1.8,
                           transform=data_crs, zorder=7.1)
            elif _claim(lon_u[i] + dx, lats[i] + dy):
                ax.text(lon_u[i] + dx, lats[i] + dy, txt, transform=data_crs,
                        color="white", fontsize=7.8, fontweight="bold",
                        ha="center", va="center", zorder=6.8,
                        path_effects=TEXT_OUTLINE)

    # Peak flight-level wind of the window, called out in its own color.
    if i_maxw is not None and np.isfinite(wspd[i_maxw]):
        dx, dy = _perp_left(i_maxw, k=-1.35)
        _claim(lon_u[i_maxw] + dx, lats[i_maxw] + dy, w=0.045, h=0.016)
        ax.text(lon_u[i_maxw] + dx, lats[i_maxw] + dy, f"{wspd[i_maxw]:.0f} kt",
                transform=data_crs, color=cmap(norm(wspd[i_maxw])), fontsize=9,
                fontweight="bold", ha="center", va="center", zorder=7.0,
                path_effects=TEXT_OUTLINE)

    # Time ticks every 5 min on the right-hand side of the track.
    for i in range(n):
        t = times[i]
        if t.minute % 5 or t.second:
            continue
        if i == i_maxw:
            continue
        dx, dy = _perp_left(i, k=-1.0)
        if not _claim(lon_u[i] + dx, lats[i] + dy, w=0.04):
            continue
        ax.text(lon_u[i] + dx, lats[i] + dy, f"{t:%H:%M}Z", transform=data_crs,
                color="#C8D2DC", fontsize=6.8, ha="center", va="center",
                zorder=6.5, path_effects=TEXT_OUTLINE)

    # The aircraft: a triangle pointing along its heading at the newest ob,
    # with heading + ground speed over the last few minutes of track.
    j0 = 0
    for j in range(n - 1, -1, -1):
        if (t1w - times[j]).total_seconds() >= 180.0:
            j0 = j; break
    hdg = gs = float("nan")
    dt_s = (t1w - times[j0]).total_seconds()
    if j0 < n - 1 and dt_s > 0:
        hdg = _bearing_deg(lats[j0], lons[j0], lats[-1], lons[-1])
        gs = _gc_nmi(lats[j0], lons[j0], lats[-1], lons[-1]) / (dt_s / 3600.0)
    ax.scatter(lon_u[-1], lats[-1], marker=(3, 0, -(hdg if np.isfinite(hdg) else 0.0)),
               s=300, facecolor="white", edgecolor="black", linewidths=1.4,
               transform=data_crs, zorder=8.6)
    _claim(lon_u[-1], lats[-1] - 0.055 * span_y, w=0.12, h=0.03)
    ax.text(lon_u[-1], lats[-1] - 0.045 * span_y,
            f"{mi.callsign}  {t1w:%H:%M:%S}Z", transform=data_crs, color="white",
            fontsize=8.5, fontweight="bold", ha="center", va="top", zorder=8.6,
            path_effects=TEXT_OUTLINE)

    def _in_frame(x, y):
        if cross_dateline:
            return True
        return extent[0] <= x <= extent[1] and extent[2] <= y <= extent[3]

    # Sondes released in the window; fixes anywhere in the frame (their tag
    # carries the time, so an older fix reads as what it is).
    drew_drops = drew_fix = False
    for d in mi.drops:
        if d.get("lat") is None or d.get("lon") is None or d.get("time") is None:
            continue
        if not (t0w <= d["time"] <= t1w):
            continue
        dx = float(_unwrap_lon(d["lon"], lon_ref))
        if not _in_frame(dx, d["lat"]):
            continue
        ax.scatter(dx, d["lat"], marker="v", s=64, facecolor="white",
                   edgecolor="black", linewidths=0.9, transform=data_crs,
                   zorder=6.2)
        ax.text(dx + 0.012 * span_x, d["lat"] + 0.012 * span_y, f"{d['ob']:02d}",
                transform=data_crs, color="white", fontsize=7, fontweight="bold",
                ha="left", va="bottom", zorder=6.3, path_effects=TEXT_OUTLINE)
        drew_drops = True
    in_frame = [v for v in mi.vdms
                if v.get("lat") is not None and v.get("lon") is not None
                and _in_frame(float(_unwrap_lon(v["lon"], lon_ref)), v["lat"])]
    # A slow-moving storm stacks every fix of the flight on one spot; the
    # newest carries the tag and the earlier ones show as small dim Ls.
    for k, v in enumerate(in_frame):
        vx = float(_unwrap_lon(v["lon"], lon_ref))
        newest = (k == len(in_frame) - 1)
        ax.text(vx, v["lat"], "L", transform=data_crs, color="white",
                fontsize=(24 if newest else 13), alpha=(1.0 if newest else 0.55),
                fontweight="bold", ha="center", va="center", zorder=7,
                path_effects=[pe.withStroke(linewidth=3.5, foreground="black"), pe.Normal()])
        if not newest:
            continue
        tag = []
        if v.get("t"):
            tag.append(f"fix {v['t']:%H:%M}Z")
        if v.get("mslp"):
            tag.append(f"{v['mslp']:.0f} hPa" + ("*" if v.get("extrap") else ""))
        if tag:
            # Below the L if that spot is free, else out to the right, else
            # the L stands alone (the stats box names the fix anyway).
            for tx, ty, ha, va in ((vx, v["lat"] - 0.05 * span_y, "center", "top"),
                                   (vx + 0.045 * span_x, v["lat"] - 0.02 * span_y,
                                    "left", "top")):
                cx_ = tx + (0.03 * span_x if ha == "left" else 0.0)
                if _claim(cx_, ty - 0.015 * span_y, w=0.07, h=0.03):
                    ax.text(tx, ty, "\n".join(tag), transform=data_crs,
                            color="white", fontsize=7.5, fontweight="bold",
                            ha=ha, va=va, zorder=7, path_effects=TEXT_OUTLINE)
                    break
        drew_fix = True

    # 10 n mi scale bar, bottom-left inside the frame.
    bar_deg = 10.0 / (60.0 * max(0.2, math.cos(math.radians(float(np.mean(lats))))))
    bx0 = extent[0] + 0.05 * span_x
    by = extent[2] + 0.05 * span_y
    ax.plot([bx0, bx0 + bar_deg], [by, by], transform=proj, color="white", lw=3.0,
            solid_capstyle="butt", zorder=8, path_effects=LINE_OUTLINE)
    ax.text(bx0 + bar_deg / 2.0, by + 0.012 * span_y, "10 n mi", transform=proj,
            color="white", fontsize=8, fontweight="bold", ha="center", va="bottom",
            zorder=8, path_effects=TEXT_OUTLINE)

    # Cyan frame hugging the map.
    mx0, mx1 = ax.get_xlim(); my0, my1 = ax.get_ylim()
    ax.add_patch(Rectangle((mx0, my0), mx1 - mx0, my1 - my0, transform=ax.transData,
                           fill=False, edgecolor=GLASS_ACCENT, linewidth=2.5,
                           zorder=30, clip_on=False))

    # --- header (legacy plate, lifted for the house header like the map) ---
    _gap_in, _plate_h_in = 0.14, 0.95
    plate_top = 1.0 - _gap_in / fig_height
    plate_bot = 1.0 - (_gap_in + _plate_h_in) / fig_height
    title_y = 0.5 * (plate_top + plate_bot)
    _hdr_mark = fb_banner.mark(fig)
    fig.add_artist(FancyBboxPatch((ax_x0 - 0.006, plate_bot), 0.62, plate_top - plate_bot,
                   boxstyle="round,pad=0,rounding_size=0.012", transform=fig.transFigure,
                   facecolor=GLASS_FILL, alpha=0.72, edgecolor=GLASS_ACCENT,
                   linewidth=2.0, zorder=8, mutation_aspect=0.5))
    storm_disp = mi.storm.title() if mi.storm else "Unknown"
    what = ("FL winds & extrap. sfc pressure" if lab_mode == "mslp"
            else "FL winds & D-value" if lab_mode == "dval" else "FL winds")
    _title = (f"Recon Close-in — {storm_disp}  ·  {mi.callsign} {mi.mission_id}"
              f"  ·  last {minutes} min, {what}")
    prof = mission_profile(mi)
    bits = [aircraft_label(mi.callsign), f"{prof['kind']} · {_profile_level_str(prof)}",
            f"ending {t1w:%d %b %H:%M:%S}Z", f"{n} obs"]
    if win["left_station"]:
        bits.append("left station · final pass")
    _sub = "  ·  ".join(bits)
    fig.text(ax_x0 + 0.005, title_y + 0.21 / fig_height, _title,
             fontsize=14.5, fontweight="bold", color="white", va="center", ha="left",
             path_effects=TEXT_OUTLINE, zorder=9)
    fig.text(ax_x0 + 0.005, title_y - 0.28 / fig_height, _sub,
             fontsize=11, fontweight="bold", color=GLASS_ACCENT, va="center",
             ha="left", path_effects=TEXT_OUTLINE, zorder=9)
    badge_left = ax_x0 + ax_w
    try:
        from tropical_outlook_wpac import draw_frostbyte_icon, BADGE_SIZE
        bsz = min(BADGE_SIZE, 1.05 / fig_height)
        got = draw_frostbyte_icon(fig, ax_x0 + ax_w, plate_top - bsz, bsz)
        if got is not None:
            badge_left = got
    except Exception:
        pass
    fb_banner.replace_legacy_header(fig, _title, _sub, marker=_hdr_mark,
                                    byline=None)

    # Legend: only what this frame drew.
    handles = [Line2D([0], [0], color="#C8D2DC", lw=1.3, label="Flight track")]
    if n_barbs:
        handles.append(Line2D([0], [0], color="#00FA9A", lw=1.6, marker=(2, 0, -55),
                              markersize=9, markeredgewidth=1.6,
                              label="FL wind barb (colored by kt)"))
    if lab_mode == "mslp":
        handles.append(Line2D([0], [0], color="white", lw=0, marker="s",
                              markerfacecolor=GLASS_FILL, markeredgecolor="#FF3B3B",
                              markersize=8, markeredgewidth=1.6,
                              label="Extrap. sfc pressure (hPa) · red = lowest"))
    elif lab_mode == "dval":
        handles.append(Line2D([0], [0], color="white", lw=0, marker="s",
                              markerfacecolor=GLASS_FILL, markeredgecolor="white",
                              markersize=8, label="D-value (m)"))
    if sf_ok.any():
        handles.append(Line2D([0], [0], color="white", lw=0, marker="o",
                              markerfacecolor="#00FA9A", markeredgecolor="black",
                              markersize=6, label="SFMR sfc wind (kt)"))
    handles.append(Line2D([0], [0], color="white", lw=0, marker="^",
                          markerfacecolor="white", markeredgecolor="black",
                          markersize=9, label="Aircraft now (points along heading)"))
    if drew_fix:
        handles.append(Line2D([0], [0], color="white", lw=0, marker=r"$\mathrm{L}$",
                              markersize=9, label="Vortex fix (VDM)"))
    if drew_drops:
        handles.append(Line2D([0], [0], color="white", lw=0, marker="v",
                              markerfacecolor="white", markeredgecolor="black",
                              markersize=7, label="Dropsonde splash"))
    leg = ax.legend(handles=handles, loc="upper right",
                    bbox_to_anchor=((0.995, 0.995) if fb_banner.banner_enabled() else (badge_left - 0.010, plate_top)),
                    bbox_transform=(ax.transAxes if fb_banner.banner_enabled() else fig.transFigure), fontsize=8,
                    facecolor=GLASS_FILL, framealpha=0.82, edgecolor=GLASS_ACCENT,
                    fancybox=True, labelspacing=0.55, borderpad=0.55,
                    handletextpad=0.5, handlelength=1.1)
    style_glass_legend(leg)

    # Stats panel, bottom-right inside the map: the aircraft right now, then
    # the extremes of the window (not of the whole flight -- that's the map).
    lines = [f"Aircraft      {mi.callsign} · {_profile_short(mi)}",
             f"Last ob       {t1w:%H:%M:%S}Z  {_fmt_latlon(lats[-1], lons[-1])}"]
    if np.isfinite(hdg) and np.isfinite(gs):
        lines.append(f"Track / GS    {hdg:03.0f}° · {gs:.0f} kt")
    if np.isfinite(p_stat[-1]):
        lines.append(f"Flight level  {p_stat[-1]:.0f} hPa  ~{_pressure_alt_ft(p_stat[-1]):,.0f} ft")
    if i_maxw is not None and np.isfinite(wspd[i_maxw]):
        lines.append(f"Max FL wind   {wspd[i_maxw]:.0f} kt   {times[i_maxw]:%H:%M:%S}Z")
    if np.isfinite(peak).any():
        k = int(np.nanargmax(peak))
        if i_maxw is None or peak[k] > wspd[i_maxw]:
            lines.append(f"Peak (10 s)   {peak[k]:.0f} kt   {times[k]:%H:%M:%S}Z")
    if sf_ok.any():
        k = int(np.nanargmax(sfmr))
        lines.append(f"Max SFMR sfc  {sfmr[k]:.0f} kt   {times[k]:%H:%M:%S}Z")
    if i_minp is not None:
        lines.append(f"Min extrap P  {lab_vals[i_minp]:.1f} hPa  {times[i_minp]:%H:%M:%S}Z  "
                     f"{_fmt_latlon(lats[i_minp], lons[i_minp])}")
    elif lab_mode == "dval" and np.isfinite(d_val).any():
        k = int(np.nanargmin(d_val))
        lines.append(f"Min D-value   {d_val[k]:+.0f} m   {times[k]:%H:%M:%S}Z")
    # Range and bearing to the newest fix, so "how far from the center" is on
    # the chart rather than left to the reader.
    fixes = [v for v in mi.vdms if v.get("lat") is not None and v.get("lon") is not None
             and v.get("t") is not None and v["t"] <= t1w + timedelta(hours=1)]
    if fixes:
        v = fixes[-1]
        rng = _gc_nmi(lats[-1], lons[-1], v["lat"], v["lon"])
        brg = _bearing_deg(lats[-1], lons[-1], v["lat"], v["lon"])
        ptxt = f"{v['mslp']:.0f} hPa" + ("*" if v.get("extrap") else "") if v.get("mslp") else "—"
        lines.append(f"Last fix      {ptxt} {v['t']:%H:%M}Z · {rng:.0f} nmi/{brg:03.0f}° from a/c")
    if not n_barbs:
        lines.append("FL winds not transmitted in this window")
    ax.text(0.982, 0.02, "\n".join(lines), transform=ax.transAxes, ha="right",
            va="bottom", multialignment="left", fontsize=7.9, fontweight="bold",
            color="white", family="DejaVu Sans Mono", zorder=9,
            path_effects=TEXT_OUTLINE,
            bbox=dict(boxstyle="round,pad=0.45", facecolor=GLASS_FILL,
                      alpha=0.80, edgecolor=GLASS_ACCENT, linewidth=1.4))

    # --- strip chart: the same window as wind and pressure against time ---
    sx0 = ax_x0
    sy0 = bot_in / fig_height
    sax = fig.add_axes([sx0, sy0, ax_w, strip_h_in / fig_height])
    sax.set_facecolor(AXES_BG_COLOR)
    x = mdates.date2num(times)
    brk = _gap_break_idx(times)
    if np.isfinite(wspd).any():
        xb, yb = _with_breaks(x, wspd, brk)
        sax.plot(xb, yb, color=GLASS_ACCENT, lw=2.0, label="FL wind",
                 path_effects=LINE_OUTLINE, zorder=4)
    if np.isfinite(peak).any():
        xb, yb = _with_breaks(x, peak, brk)
        sax.plot(xb, yb, color="white", lw=1.1, linestyle=(0, (2, 2)),
                 label="Peak 10-s", zorder=3.5)
    if sf_ok.any():
        sax.scatter(x[sf_ok], sfmr[sf_ok], c=sfmr[sf_ok], cmap=cmap, norm=norm,
                    s=16, edgecolors="black", linewidths=0.3, label="SFMR sfc",
                    zorder=4.5)
    sax.set_ylabel("kt", color="white", fontsize=9, fontweight="bold")
    sax.grid(True, color=GRID_COLOR, alpha=0.5, linestyle=(0, (3, 3)), linewidth=0.6)
    sax.tick_params(colors="white", labelsize=8.5)
    sax.xaxis.set_major_locator(mdates.MinuteLocator(byminute=range(0, 60, 5)))
    sax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%MZ"))
    sax.set_xlim(x[0], x[-1] + (x[-1] - x[0]) * 0.01)
    sax.set_ylim(bottom=0)
    for s in sax.spines.values():
        s.set_edgecolor(GLASS_ACCENT); s.set_linewidth(1.6)
    handles2 = [Line2D([0], [0], color=GLASS_ACCENT, lw=2.0, label="FL wind (kt)")]
    if np.isfinite(peak).any():
        handles2.append(Line2D([0], [0], color="white", lw=1.1, linestyle=(0, (2, 2)),
                               label="Peak 10-s (kt)"))
    if sf_ok.any():
        handles2.append(Line2D([0], [0], color="white", lw=0, marker="o",
                               markerfacecolor="#00FA9A", markeredgecolor="black",
                               markersize=5, label="SFMR sfc (kt)"))
    if lab_mode and np.isfinite(lab_vals).any():
        pax = sax.twinx()
        xb, yb = _with_breaks(x, lab_vals, brk)
        pax.plot(xb, yb, color="#FFD700", lw=2.0, path_effects=LINE_OUTLINE, zorder=4.2)
        pax.set_ylabel("hPa" if lab_mode == "mslp" else "D-value (m)",
                       color="#FFD700", fontsize=9, fontweight="bold")
        pax.tick_params(colors="#FFD700", labelsize=8.5)
        for s in pax.spines.values():
            s.set_edgecolor(GLASS_ACCENT); s.set_linewidth(1.6)
        pax.set_xlim(sax.get_xlim())
        handles2.append(Line2D([0], [0], color="#FFD700", lw=2.0,
                               label=("Extrap. sfc pressure (hPa)" if lab_mode == "mslp"
                                      else "D-value (m)")))
        if i_minp is not None:
            sax.axvline(x[i_minp], color="#FF3B3B", lw=1.4, linestyle=(0, (4, 2)),
                        zorder=3, alpha=0.9)
            pax.annotate(f"{lab_vals[i_minp]:.1f}", (x[i_minp], lab_vals[i_minp]),
                         xytext=(8, 10), textcoords="offset points", color="white",
                         fontsize=8.5, fontweight="bold", path_effects=TEXT_OUTLINE,
                         zorder=9,
                         bbox=dict(boxstyle="round,pad=0.25", facecolor=GLASS_FILL,
                                   alpha=0.9, edgecolor="#FF3B3B", linewidth=1.4))
    leg2 = sax.legend(handles=handles2, loc="lower right", bbox_to_anchor=(1.0, 1.0),
                      fontsize=7.5, ncol=len(handles2), facecolor=GLASS_FILL,
                      framealpha=0.82, edgecolor=GLASS_ACCENT, fancybox=True,
                      borderpad=0.4, handlelength=1.2, columnspacing=1.0)
    style_glass_legend(leg2)
    sax.set_title(f"The same {minutes} minutes against time", color="white",
                  fontsize=9.5, fontweight="bold", loc="left", pad=4,
                  path_effects=TEXT_OUTLINE)

    _draw_wind_colorbar(fig, left_in, 0.50, 5.6, 0.18,
                        "Wind speed (kt) — FL barbs & SFMR surface dots")
    fig.text(ax_x0 + ax_w, 0.16 / fig_height,
             "Data: NOAA / USAF 53rd WRS aircraft recon — HDOB & VDM via NHC / IEM",
             ha="right", va="bottom", fontsize=8.5, color=BYLINE_GRAY)
    if not fb_banner.lite():
        fig.text(ax_x0 + ax_w, 0.03 / fig_height, "created by: Evan J. Lane",
                 ha="right", va="bottom", fontsize=7.5, color=BYLINE_GRAY)

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    if draw_map_watermark:
        try:
            draw_map_watermark(ax)
        except Exception:
            pass
    out = os.path.join(_mission_outdir(mi, out_dir),
                       f"recon_closeup_{mi.slug}_{t1w:%Y%m%d_%H%M}Z.png")
    fig.savefig(out, dpi=150, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Generated {out}")
    return out


# =============================================================================
#  Product 2: time-series dashboard
# =============================================================================
# HDOBs stream every 30 s, message by 10-minute message; a hole much longer
# than one message is a transmission gap (or, on a ground check, the crew
# powering the system down between attempts), and a line drawn across it is a
# trend nobody measured -- AF304's two Kona ramp sets, 2 h apart, drew as one
# long steady climb until these breaks existed.
TS_GAP_BREAK_S = 900.0


def _gap_break_idx(t):
    """Indices i where the step t[i] -> t[i+1] exceeds the break threshold."""
    if len(t) < 2:
        return np.array([], dtype=int)
    dt = np.array([(t[i + 1] - t[i]).total_seconds() for i in range(len(t) - 1)])
    return np.where(dt > TS_GAP_BREAK_S)[0]


def _with_breaks(x, y, brk):
    """(x2, y2) with a NaN vertex spliced in after each break index, so a line
    plot shows a hole over the gap instead of bridging it."""
    y = np.asarray(y, dtype=float)
    if brk.size == 0:
        return x, y
    return np.insert(x, brk + 1, x[brk]), np.insert(y, brk + 1, np.nan)


def plot_recon_timeseries(mi, out_dir=OUTPUT_DIR, full_track=False):
    a = mi.arrays()
    t = a["t"]
    if len(t) < 3:
        _dbg(f"{mi.key}: too few obs for a time series")
        return None
    x = mdates.date2num(t)
    grounded = mission_profile(mi)["kind"] == "Ground check"
    brk = _gap_break_idx(t)

    def _bplot(ax, y, **kw):
        """ax.plot with the mission's transmission gaps left open."""
        xb, yb = _with_breaks(x, y, brk)
        ax.plot(xb, yb, **kw)

    # Window the axes on the tasked pattern, by the same rule as the track map:
    # a deployment leg otherwise squeezes the eyewall passes into the last third
    # of the x-axis. The traces are drawn in FULL and only the window moves, but
    # every panel's y-range and every either/or decision below is measured
    # inside it -- a climb-out temperature or a ferry rain shower must not set
    # the scale for what happened on station.
    onstn = None if full_track else _onstation_mask(
        mi, np.where(a["pos_ok"], a["lat"], np.nan),
        np.where(a["pos_ok"], a["lon"], np.nan))
    vis = np.ones(len(t), bool) if onstn is None else onstn
    xv = x[vis]
    xpad = 0.02 * max(float(xv.max()) - float(xv.min()), 1e-9)
    xlim = (float(xv.min()) - xpad, float(xv.max()) + xpad)
    x_left = xlim[0] if onstn is not None else x[0]

    def _vis_max(key, floor=np.nan):
        """Largest finite value of a series inside the window."""
        arr = np.asarray(a[key])[vis]
        return float(np.nanmax(arr)) if np.isfinite(arr).any() else floor

    def _vis_frac(key):
        arr = np.asarray(a[key])[vis]
        return float(np.isfinite(arr).mean()) if arr.size else 0.0

    fig = plt.figure(figsize=(14, 10.2), facecolor=FIG_BG_COLOR)
    # Every panel's legend sits UNDER its panel, in the gap below it -- nothing
    # covers a trace. The bottom panel's gap has to hold its tick labels and the
    # time axis label as well, hence the roomier bottom margin.
    gs = fig.add_gridspec(3, 1, left=0.075, right=0.925, top=0.905, bottom=0.145,
                          hspace=0.16, height_ratios=[1.35, 1.0, 1.0])
    ax_w = fig.add_subplot(gs[0])
    ax_p = fig.add_subplot(gs[1], sharex=ax_w)
    ax_t = fig.add_subplot(gs[2], sharex=ax_w)
    for ax in (ax_w, ax_p, ax_t):
        ax.set_facecolor(AXES_BG_COLOR)
        ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)
        for sp in ax.spines.values():
            sp.set_color(GLASS_ACCENT); sp.set_linewidth(1.8)

    # --- Panel 1: winds ---
    # Coverage, not existence: a G-IV can transmit ONE finite FL wind in 600 obs,
    # and a lone point draws no line at all -- an empty panel under a legend
    # promising two traces. Mark the points when they are too sparse to connect,
    # and say so outright when there is next to nothing.
    have_wind = np.isfinite(a["wspd"]).any()
    wcov, scov = _vis_frac("wspd"), _vis_frac("sfmr")
    w_dots = {"marker": ".", "markersize": 5} if 0 < wcov < 0.05 else {}
    s_dots = {"marker": ".", "markersize": 5} if 0 < scov < 0.05 else {}
    if np.isfinite(a["peak"]).any():
        _bplot(ax_w, a["peak"], color="white", lw=1.0, alpha=0.75, zorder=3,
               label="Peak 10-s FL wind", **w_dots)
    if have_wind:
        _bplot(ax_w, a["wspd"], color=GLASS_ACCENT, lw=2.3, zorder=4,
               label="Flight-level wind", **w_dots)
        # Reduced-to-surface estimate: the TS/Hurricane/Major reference lines
        # are SURFACE thresholds, so give the trace they should be read against.
        est = a["wspd"] * _sfc_reduction(a["p_stat"])
        if np.isfinite(est).any():
            _bplot(ax_w, est, color="#A9E8FF", lw=1.8, ls=(0, (4, 2)),
                   zorder=4.5, label="Est. sfc wind (FL × 0.75–0.90)", **w_dots)
    if np.isfinite(a["sfmr"]).any():
        _bplot(ax_w, a["sfmr"], color="#FFA500", lw=2.3, zorder=5,
               label="SFMR surface wind", **s_dots)
    top = np.nanmax([_vis_max("wspd"), _vis_max("sfmr"), _vis_max("peak"), 40.0])
    ax_w.set_ylim(0, top * 1.22)
    for thr, lab in ((34, "TS"), (64, "Hurricane"), (96, "Major")):
        if top * 1.22 > thr:
            ax_w.axhline(thr, color=WIND_COLORS[{34: 2, 64: 3, 96: 5}[thr]], lw=0.9,
                         ls=(0, (5, 4)), alpha=0.75, zorder=2)
            ax_w.text(x_left, thr, f" {lab}", color=WIND_COLORS[{34: 2, 64: 3, 96: 5}[thr]],
                      fontsize=7.5, fontweight="bold", va="bottom", ha="left",
                      zorder=2.5, path_effects=LINE_OUTLINE)
    ax_w.set_ylabel("Wind (kt)", weight="bold")
    if grounded:
        # Calm-zero traces hugging the axis read as a rendering failure unless
        # the chart says out loud that the aircraft never left the ramp.
        ax_w.text(0.5, 0.5, "GROUND SYSTEM CHECK — aircraft on deck, never "
                  "airborne (winds calm at the ramp)",
                  transform=ax_w.transAxes, ha="center", va="center", fontsize=11,
                  color="#FFC64D", fontweight="bold", path_effects=LINE_OUTLINE)
    elif wcov < 0.01 and scov < 0.01:
        ax_w.text(0.5, 0.5, "flight-level winds not transmitted on this mission",
                  transform=ax_w.transAxes, ha="center", va="center", fontsize=11,
                  color=BYLINE_GRAY, fontweight="bold")
    if ax_w.get_legend_handles_labels()[0]:
        style_glass_legend(ax_w.legend(loc="upper center",
                                       bbox_to_anchor=(0.5, -0.06), ncol=4,
                                       fontsize=8.5, borderaxespad=0.0))

    # Vortex-fix vlines across all panels.
    for v in mi.vdms:
        if not v.get("t") or not (t[0] <= v["t"] <= t[-1]):
            continue
        vx = mdates.date2num(v["t"])
        for ax in (ax_w, ax_p, ax_t):
            ax.axvline(vx, color="#D0D0D0", lw=1.0, ls=(0, (2, 3)), alpha=0.8, zorder=1.8)
        lab = f"fix {v['t']:%H:%M}Z" + (f"\n{v['mslp']:.0f} hPa" if v.get("mslp") else "")
        # All at the top now: the legend that used to sit in the panel's
        # upper-left (and pushed early fixes down to clear it) is below the panel.
        ytop = ax_w.get_ylim()[1] * 0.985
        ax_w.text(vx, ytop, lab, rotation=0, fontsize=7,
                  color="#D0D0D0", fontweight="bold", ha="center", va="top",
                  zorder=6, path_effects=LINE_OUTLINE)

    # --- Panel 2: pressure / height ---
    # Extrap sfc pressure is the storm signal on low-level (P-3 / C-130)
    # missions; a high-level G-IV only emits it during climb/descent, where it
    # would draw two stubs at the panel edges while the D-value that covers the
    # WHOLE cruise goes unshown. Pick the series with real coverage.
    # Measured inside the window on purpose: a G-IV's extrapolated pressure comes
    # from the climb and descent, which are exactly what the window trims, so
    # judging coverage over the whole flight would pick a series that has nothing
    # to show in the part you are looking at.
    ax_p2 = ax_p.twinx()
    frac_psfc = _vis_frac("p_sfc")
    have_dval = np.isfinite(np.asarray(a["d_val"])[vis]).any()
    p_series = None                       # which series panel 2 actually drew
    if frac_psfc >= 0.25 or (frac_psfc > 0 and not have_dval):
        p_series = "p_sfc"
        _bplot(ax_p, a["p_sfc"], color="#7CFC00", lw=2.3, zorder=4,
               label="Extrapolated sfc pressure")
        ax_p.set_ylabel("Extrap sfc pressure (hPa)", weight="bold")
    elif have_dval:
        p_series = "d_val"
        _bplot(ax_p, a["d_val"], color="#7CFC00", lw=2.3, zorder=4,
               label="D-value (obs − std height)")
        ax_p.set_ylabel("D-value (m)", weight="bold")
    else:
        ax_p.set_ylabel("Pressure", weight="bold")
    if np.isfinite(a["ght"]).any():
        _bplot(ax_p2, a["ght"], color=BYLINE_GRAY, lw=1.4, ls="--", zorder=3,
               label="Geopotential height")
        ax_p2.set_ylabel("Flight geopot. height (m)", weight="bold", color="white")
        ax_p2.tick_params(colors="white")
    h_p, l_p = ax_p.get_legend_handles_labels()
    h_p2, l_p2 = ax_p2.get_legend_handles_labels()
    # Legend sits UNDER the middle panel (in the gap above the thermo panel),
    # not over the pressure trace.
    leg_p = ax_p.legend(h_p + h_p2, l_p + l_p2, loc="upper center",
                        bbox_to_anchor=(0.5, -0.06), ncol=2, fontsize=8.5,
                        borderaxespad=0.0)
    style_glass_legend(leg_p)

    # --- Panel 3: thermo + rain ---
    ax_t2 = ax_t.twinx()
    if np.isfinite(a["temp"]).any():
        _bplot(ax_t, a["temp"], color="#FF6347", lw=2.0, zorder=4, label="Temperature")
    if np.isfinite(a["dewp"]).any():
        _bplot(ax_t, a["dewp"], color="#32CD32", lw=1.8, zorder=3.8, label="Dew point")
    ax_t.set_ylabel("Flight-level T / Td (°C)", weight="bold")
    rain_top = _vis_max("rain", floor=0.0)
    if rain_top > 0:
        ax_t2.bar(x, np.where(np.isfinite(a["rain"]), a["rain"], 0.0),
                  width=(x[1] - x[0]) if len(x) > 1 else 0.0003, color="#4A90D9",
                  alpha=0.55, zorder=2, label="SFMR rain rate")
        ax_t2.set_ylim(0, max(rain_top * 1.5, 5))
        ax_t2.set_ylabel("SFMR rain rate (mm h⁻¹)", weight="bold", color="white")
        ax_t2.tick_params(colors="white")
    else:
        ax_t2.set_yticks([])
    h_t, l_t = ax_t.get_legend_handles_labels()
    h_t2, l_t2 = ax_t2.get_legend_handles_labels()
    # Bottom panel: legend straight under the tick labels like the other two,
    # with the time-axis label below it (set_label_coords further down puts it
    # there). Figure coordinates because the panel's own footer is in the way and
    # its height changes with the window.
    leg_t = ax_t.legend(h_t + h_t2, l_t + l_t2, loc="lower center",
                        bbox_to_anchor=(0.5, 0.093), bbox_transform=fig.transFigure,
                        ncol=3, fontsize=8.5, borderaxespad=0.0)
    style_glass_legend(leg_t)

    # Apply the window last: the panels have finished autoscaling, and the y-range
    # of a shared-x panel would otherwise still be set by the trimmed transit.
    if onstn is not None:
        w = np.where(vis)[0]
        i0, i1 = int(w[0]), int(w[-1])
        _dbg(f"{mi.key}: series windowed on the tasked pattern — "
             f"{vis.sum()} of {len(t)} obs, on station "
             f"{t[i0]:%H:%M}Z–{t[i1]:%H:%M}Z")
        # Scale panel 2 by the series it DREW: hPa and metres share the axis
        # name but nothing else, and pooling them flattens the trace.
        for ax, keys in ((ax_p, (p_series,) if p_series else ()),
                         (ax_p2, ("ght",)), (ax_t, ("temp", "dewp"))):
            if not keys:
                continue
            vals = np.concatenate([np.asarray(a[k])[vis] for k in keys])
            vals = vals[np.isfinite(vals)]
            if vals.size:
                lo, hi = float(vals.min()), float(vals.max())
                pad = max(0.08 * (hi - lo), 0.5)
                ax.set_ylim(lo - pad, hi + pad)
        ax_w.set_xlim(*xlim)                      # shared -> moves all three

    # Shared x formatting; hide upper-panel tick labels.
    ax_t.xaxis.set_major_formatter(mdates.DateFormatter("%H:%MZ"))
    xdate = (f"{mi.t0:%d %b %Y}" if mi.t1.date() == mi.t0.date()
             else f"{mi.t0:%d %b} – {mi.t1:%d %b %Y}")
    xnote = ""
    if onstn is not None:
        xnote = (f"  ·  on station {t[i0]:%H:%M}–{t[i1]:%H:%M}Z "
                 f"(transit off-axis)")
    ax_t.set_xlabel(f"Time (UTC), {xdate}{xnote}", weight="bold")
    # Pinned under the legend, in figure coords: the default sits it right below
    # the tick labels, which is where the legend now goes.
    ax_t.xaxis.set_label_coords(0.5, 0.058, transform=fig.transFigure)
    for ax in (ax_w, ax_p):
        plt.setp(ax.get_xticklabels(), visible=False)
    for ax in (ax_w, ax_p, ax_p2, ax_t, ax_t2):
        for lb in ax.get_xticklabels() + ax.get_yticklabels():
            lb.set_path_effects(TEXT_OUTLINE)
        # Axis labels: cyan letters with a black outline (matches the climate suite).
        ax.xaxis.label.set_color(GLASS_ACCENT)
        ax.yaxis.label.set_color(GLASS_ACCENT)
        ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
        ax.yaxis.label.set_path_effects(TEXT_OUTLINE)
        for sp in ax.spines.values():
            sp.set_color(GLASS_ACCENT)
        for ln in ax.get_lines():
            lw = ln.get_linewidth()
            if lw and lw > 0:
                ln.set_path_effects([pe.withStroke(linewidth=lw + 1.8, foreground="black"),
                                     pe.Normal()])

    storm_disp = mi.storm.title() if mi.storm else "Unknown"
    title = (f"Recon Observations — {storm_disp}  ·  {mi.callsign} mission "
             f"{mi.mission_id}  ({BASIN_PRODUCTS[mi.basin]['label']})")
    try:
        frost_header(fig, title, x0=0.075, x1=0.925)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)
    fig.text(0.925, 0.928, _mission_subtitle(mi), ha="right", va="top", fontsize=9,
             color=GLASS_ACCENT, fontweight="bold", path_effects=LINE_OUTLINE)
    fig.text(0.925, 0.012,
             "Data: NOAA / USAF 53rd WRS High-Density Obs (HDOB) via NHC / IEM",
             ha="right", va="bottom", fontsize=8.5, color=BYLINE_GRAY)

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=[ax_w, ax_p, ax_t])
    if draw_map_watermark:
        draw_map_watermark(ax_w)
    out = os.path.join(_mission_outdir(mi, out_dir),
                       f"recon_ts_{mi.slug}_{mi.t1:%Y%m%d_%H%M}Z.png")
    fig.savefig(out, dpi=170, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Generated {out}")

    # Interactive copy. A recon trace is the product where "what exactly was
    # the SFMR wind at 1843Z" is the question, and a 170-dpi PNG of a
    # ten-hour pattern cannot answer it. Non-fatal, like every other export.
    try:
        _emit_interactive_ts(mi, a, vis, p_series, out)
    except Exception as e:                                      # noqa: BLE001
        _dbg(f"{mi.key}: interactive time series skipped ({type(e).__name__}: {e})")
    return out


def _emit_interactive_ts(mi, a, vis, p_series, png_path):
    """Hand the recon time series to fb_meteogram_web.

    The figure stacks three panels and hangs a twin axis off two of them;
    stacked panels each own their y-axis here, so the twins (geopotential
    height, SFMR rain rate) become panels of their own. That is not a
    compromise — a twin axis is how you fit two units on one panel when
    vertical space is scarce, and scrolling space is not.

    Only the WINDOWED samples travel, so the page opens on the same stretch of
    the flight the figure shows. Everything is already computed; the estimated
    surface wind is the one derived series, and it uses the figure's own
    _sfc_reduction so the two cannot disagree."""
    import fb_meteogram_web as W

    times = [t for t, keep in zip(a["t"], vis) if keep]
    # The figure leaves transmission gaps open (_with_breaks); splice one None
    # sample into the middle of each here too, so the page's lines break in
    # the same places instead of bridging what the PNG refuses to.
    gaps = list(_gap_break_idx(times))

    def _open_gaps(vals):
        vals = list(vals)
        for i in reversed(gaps):
            vals.insert(i + 1, None)
        return vals

    def col(key):
        arr = np.asarray(a[key], dtype=float)[vis]
        return _open_gaps(None if not np.isfinite(v) else float(v) for v in arr)

    est = np.asarray(a["wspd"], dtype=float) * _sfc_reduction(a["p_stat"])
    est = _open_gaps(None if not np.isfinite(v) else float(v) for v in est[vis])
    for i in reversed(gaps):
        times.insert(i + 1, times[i] + (times[i + 1] - times[i]) / 2)

    def keep(*ss):
        return [x for x in ss if x is not None]

    def line(key, label, name, color, width=2.0, dash=None, emphasis=False,
             mode="line", values=None):
        vals = values if values is not None else col(name)
        if not any(v is not None for v in vals):
            return None
        return W.series(key, label, vals, color, width, dash,
                        emphasis=emphasis, mode=mode)

    panels = [
        W.panel("wind", "Wind (kt)", unit="kt", color="#00BFFF", digits=0,
                floor=0,
                series_=keep(
                    line("wspd", "Flight-level wind", "wspd", "#00BFFF", 2.3,
                         emphasis=True),
                    line("sfmr", "SFMR surface wind", "sfmr", "#FFA500", 2.3),
                    line("est", "Est. sfc wind", None, "#A9E8FF", 1.8, [4, 2],
                         values=est),
                    line("peak", "Peak 10-s FL wind", "peak", "#FFFFFF", 1.0))),
    ]

    if p_series == "p_sfc":
        panels.append(W.panel("psfc", "Extrap sfc pressure (hPa)", unit="hPa",
                              color="#7CFC00", digits=1,
                              series_=keep(line("psfc", "Extrapolated sfc pressure",
                                                "p_sfc", "#7CFC00", 2.3,
                                                emphasis=True))))
    elif p_series == "d_val":
        panels.append(W.panel("dval", "D-value (m)", unit="m", color="#7CFC00",
                              digits=0,
                              series_=keep(line("dval", "D-value (obs − std height)",
                                                "d_val", "#7CFC00", 2.3,
                                                emphasis=True))))

    panels += [
        W.panel("ght", "Flight geopot. height (m)", unit="m", color="#9C9C9C",
                digits=0,
                series_=keep(line("ght", "Geopotential height", "ght",
                                  "#9C9C9C", 1.6, [5, 3], emphasis=True))),
        W.panel("thermo", "Flight-level T / Td (°C)", unit="°C",
                color="#FF6347", digits=1,
                series_=keep(
                    line("t", "Temperature", "temp", "#FF6347", 2.0,
                         emphasis=True),
                    line("td", "Dew point", "dewp", "#32CD32", 1.8))),
        # Rain rate is a bucket amount, not a value sampled at an instant —
        # bars on the figure, bars here.
        W.panel("rain", "SFMR rain rate (mm/h)", unit="mm/h", color="#4A90D9",
                digits=1, floor=0,
                series_=keep(line("rain", "SFMR rain rate", "rain", "#4A90D9",
                                  2.0, mode="bars", emphasis=True))),
    ]

    base = os.path.splitext(os.path.basename(png_path))[0]
    return W.emit(
        os.path.dirname(png_path), base,
        # The subtitle already opens with the aircraft label, so naming the
        # airframe in the title too says it twice and identifies the FLIGHT
        # not at all — the callsign and the storm are what tell two sorties
        # apart on a day with four aircraft up.
        meta={"title": " — ".join(x for x in (
                  "Recon", mi.callsign.replace("-", " "),
                  (mi.storm if mi.storm and mi.storm != "UNKNOWN" else "")) if x),
              "subtitle": _mission_subtitle(mi),
              "stamp": f"{mi.t1:%Y-%m-%d %H%MZ}",
              "slug": mi.slug},
        times=times, panels=panels, png_name=os.path.basename(png_path))


# =============================================================================
#  Product 3: dropsonde skew-Ts
# =============================================================================
def _fmt_wind(w):
    if not w or not np.isfinite(w[1]):
        return "—"
    return f"{w[0]:03.0f}° / {w[1]:.0f} kt"


def _pressure_alt_ft(p_hpa):
    """ISA pressure altitude (ft) for a static pressure -- what FLxxx means.
    Troposphere formula below the 11-km tropopause (226.32 hPa), isothermal
    layer above it (G-IV drops release near FL410-450)."""
    if p_hpa >= 226.321:
        h_m = 44330.77 * (1.0 - (p_hpa / 1013.25) ** 0.190263)
    else:
        h_m = 11000.0 + 6341.62 * math.log(226.321 / p_hpa)
    return h_m * 3.28084


def _release_level_str(p_rel):
    """'FL100  ·  694 hPa' for the sonde release pressure (FL to nearest 5)."""
    if not np.isfinite(p_rel) or not (90.0 < p_rel < 1000.0):
        return "—"
    fl = int(round(_pressure_alt_ft(p_rel) / 500.0) * 5)
    return f"FL{fl:03d}  ·  {p_rel:.0f} hPa"


# Hodograph pressure bands (ascending for BoundaryNorm): magenta aloft ->
# cyan near the surface, matching the house accent at the bottom of the column.
_HODO_BOUNDS = [0, 300, 500, 700, 850, 1100]
_HODO_COLORS = ["#FF3DFF", "#FFA500", "#FFD700", "#7CFC00", GLASS_ACCENT]


def _draw_hodograph(fig, p_all, wd_all, ws_all, px, pw_, hy=0.104, hw=0.180):
    """Compact hodograph inset centered in the info-panel column, trace
    colormapped by pressure band, with a mini band colorbar beneath. Skipped
    quietly when fewer than 4 wind levels exist. Returns True if drawn."""
    from metpy.plots import Hodograph
    wm = np.isfinite(ws_all) & np.isfinite(wd_all)
    if wm.sum() < 4:
        return False
    th = np.deg2rad(wd_all[wm])
    u = -ws_all[wm] * np.sin(th)
    v = -ws_all[wm] * np.cos(th)
    p = p_all[wm]
    order = np.argsort(-p)                       # surface -> top
    u, v, p = u[order], v[order], p[order]

    fw, fh = fig.get_size_inches()
    hh = hw * fw / fh                            # square in inches
    hx = px + (pw_ - hw) / 2.0
    axh = fig.add_axes([hx, hy, hw, hh], zorder=9)
    axh.set_facecolor(AXES_BG_COLOR)
    rmax = max(40.0, 20.0 * math.ceil((float(np.max(np.hypot(u, v))) + 8.0) / 20.0))
    hodo = Hodograph(axh, component_range=rmax)
    hodo.add_grid(increment=20, color=GRID_COLOR, linestyle=":", linewidth=0.8)
    cmap = mcolors.ListedColormap(_HODO_COLORS)
    norm = mcolors.BoundaryNorm(_HODO_BOUNDS, cmap.N)
    lc = hodo.plot_colormapped(u, v, p, cmap=cmap, norm=norm, linewidth=2.4)
    try:
        lc.set_path_effects([pe.withStroke(linewidth=4.2, foreground="black"),
                             pe.Normal()])
    except Exception:
        pass
    axh.plot(u[0], v[0], marker="o", ms=5, color="white", mec="black", mew=0.8,
             zorder=11)                          # surface end of the trace
    for r in range(20, int(rmax) + 1, 40):       # ring labels every other ring
        axh.text(r, 2.0, f"{r}", fontsize=5.5, color=BYLINE_GRAY, zorder=10)
    axh.set_xticks([]); axh.set_yticks([])
    for sp in axh.spines.values():
        sp.set_color(GLASS_ACCENT); sp.set_linewidth(1.4)
    fig.text(hx + hw / 2, hy + hh + 0.005, "Hodograph (kt)  ·  ● = surface",
             fontsize=8, fontweight="bold", color="white", ha="center",
             va="bottom", path_effects=LINE_OUTLINE, zorder=9)
    cax = fig.add_axes([hx, hy - 0.020, hw, 0.010], zorder=9)
    cb = fig.colorbar(plt.cm.ScalarMappable(cmap=cmap, norm=norm), cax=cax,
                      orientation="horizontal")
    cb.set_ticks([300, 500, 700, 850])
    cb.set_ticklabels(["300", "500", "700", "850"])
    cb.ax.tick_params(colors="white", labelsize=5.5, length=2, pad=1)
    cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(0.9)
    return True


def plot_drop_skewt(mi, d, seq, total, out_dir=OUTPUT_DIR):
    """One FrostByte-themed skew-T for dropsonde `d` (seq/total in mission)."""
    import metpy.calc as mpcalc
    from metpy.plots import SkewT
    from metpy.units import units

    levs = d["levels"]
    p_all = np.array([r["p"] for r in levs], dtype=float)
    t_all = np.array([r["t"] for r in levs], dtype=float)
    td_all = np.array([r["td"] for r in levs], dtype=float)
    wd_all = np.array([r["wdir"] for r in levs], dtype=float)
    ws_all = np.array([r["wspd"] for r in levs], dtype=float)

    tm = np.isfinite(t_all)
    dm = np.isfinite(td_all)

    # --- adaptive frame: bottom hugs the surface, TOP sits at the release
    # level (a 700-hPa eyewall drop should not drag the frame to 100 hPa) ---
    has_any = np.isfinite(t_all) | np.isfinite(td_all) | np.isfinite(ws_all)
    p_data = p_all[has_any] if has_any.any() else p_all
    p_bot = min(1050.0, 25.0 * math.ceil((float(p_data.max()) + 15.0) / 25.0))
    p_top = max(100.0, 25.0 * math.floor((float(p_data.min()) - 30.0) / 25.0))
    if p_bot - p_top < 150.0:                    # never a pinhole frame
        p_top = max(100.0, p_bot - 150.0)

    # MetPy's rotation shears in AXES space, so a shallow frame at 45° would
    # still absorb a full frame-width of shear and blow the x-axis out to
    # absurd labels. Scale the rotation down with the log-p span (RAOB-style
    # low-level zoom) so shallow eyewall drops stay gently skewed and legible.
    logspan = math.log10(p_bot / p_top)
    rot = min(45.0, max(20.0, 45.0 * logspan / 0.75))

    fig = plt.figure(figsize=(11.2, 10.2), facecolor=FIG_BG_COLOR)
    skew = SkewT(fig, rotation=rot, rect=[0.068, 0.070, 0.575, 0.815], aspect="auto")
    skew.ax.set_facecolor(AXES_BG_COLOR)
    skew.ax.set_ylim(p_bot, p_top)

    # Fit xlim through the skew transform so no trace exits the frame: map
    # each (T, p) to display space, shear it down to the bottom axis, and read
    # back the bottom-equivalent temperature. The °C-per-pixel scale changes
    # with each xlim, so iterate to convergence.
    fit_t = np.concatenate([t_all[tm], td_all[dm]])
    fit_p = np.concatenate([p_all[tm], p_all[dm]])
    xlim = (-35.0, 45.0)
    if fit_t.size:
        for _ in range(12):                     # eq depends on xspan: iterate
            skew.ax.set_xlim(*xlim)
            tr, inv = skew.ax.transData, skew.ax.transData.inverted()
            y_bot = tr.transform((0.0, p_bot))[1]
            eq = [inv.transform((tr.transform((tv, pv))[0], y_bot))[0]
                  for tv, pv in zip(fit_t, fit_p)]
            new = (math.floor(min(eq)) - 5.0, math.ceil(max(eq)) + 5.0)
            done = abs(new[0] - xlim[0]) < 0.5 and abs(new[1] - xlim[1]) < 0.5
            xlim = new
            if done:
                break
    skew.ax.set_xlim(*xlim)

    # Cyan diagonal glass bands (house skew-T backdrop, from skewt.py).
    for x1, x2 in zip(np.linspace(xlim[0] - 90, xlim[1] - 8, 8),
                      np.linspace(xlim[0] - 80, xlim[1] + 2, 8)):
        skew.shade_area(y=[p_bot, p_top], x1=x1, x2=x2, color="cyan",
                        alpha=0.07, zorder=1)

    skew.plot_dry_adiabats(linewidth=1.0, color="#B07040", alpha=0.55,
                           ls=(0, (3, 1, 1, 1)))
    skew.plot_moist_adiabats(linewidth=1.0, color="#9B7BD4", alpha=0.5, ls="-.")
    skew.plot_mixing_lines(linewidth=1.0, color="#02a322", alpha=0.5,
                           ls=(5, (10, 3)))
    skew.ax.axvline(0, color="cyan", linestyle="--", linewidth=1.6, alpha=0.8)
    line_pe = [pe.withStroke(linewidth=4.2, foreground="black"), pe.Normal()]
    if tm.any():
        skew.plot(p_all[tm] * units.hPa, t_all[tm] * units.degC, color="#FF6347",
                  linewidth=2.6, path_effects=line_pe, label="Temperature")
    if dm.any():
        skew.plot(p_all[dm] * units.hPa, td_all[dm] * units.degC, color="#32CD32",
                  linewidth=2.4, path_effects=line_pe, label="Dew point")

    # Surface-based parcel + CAPE/CIN shading, on the T+Td-complete rows.
    cape = cin = pwat = lcl_p = frz_p = None
    both = tm & dm
    if both.sum() >= 5 and (p_all[both].max() - p_all[both].min()) > 250:
        pq = p_all[both] * units.hPa
        tq = t_all[both] * units.degC
        tdq = td_all[both] * units.degC
        try:
            prof = mpcalc.parcel_profile(pq, tq[0], tdq[0]).to("degC")
            skew.plot(pq, prof, color="white", linewidth=1.8, ls="--",
                      path_effects=line_pe, label="SB parcel")
            skew.shade_cape(pq, tq, prof, alpha=0.18)
            skew.shade_cin(pq, tq, prof, tdq, alpha=0.18)
            # CAPE/CIN from the SAME parcel that is drawn/shaded, so the
            # number can never disagree with the picture
            # (surface_based_cape_cin re-derives its own and zeroes out on
            # some recon profiles).
            cape, cin = mpcalc.cape_cin(pq, tq, tdq, prof)
        except Exception as e:
            _dbg(f"drop OB{d['ob']:02d}: parcel curve skipped ({e})")
        try:
            pwat = mpcalc.precipitable_water(pq, tdq)
        except Exception:
            pass
        try:
            lcl_p, _ = mpcalc.lcl(pq[0], tq[0], tdq[0])
        except Exception:
            pass
    if tm.sum() >= 2 and np.nanmin(t_all) < 0 < np.nanmax(t_all):
        try:                                    # first 0°C crossing, sfc-up
            order = np.argsort(-p_all[tm])
            tt, pp = t_all[tm][order], p_all[tm][order]
            i = int(np.argmax(tt < 0))
            if i > 0:
                frz_p = float(np.interp(0.0, [tt[i], tt[i - 1]], [pp[i], pp[i - 1]]))
        except Exception:
            pass

    wm_mask = (np.isfinite(ws_all) & np.isfinite(wd_all)
               & (p_all <= p_bot) & (p_all >= p_top))
    if wm_mask.any():
        idx = np.where(wm_mask)[0][:: max(1, int(wm_mask.sum()) // 30)]
        th = np.deg2rad(wd_all[idx])
        u = -ws_all[idx] * np.sin(th)
        v = -ws_all[idx] * np.cos(th)
        skew.plot_barbs(p_all[idx] * units.hPa, u * units.knots, v * units.knots,
                        color="white", length=6.2, xloc=0.958,
                        path_effects=[pe.withStroke(linewidth=2.0, foreground="black"),
                                      pe.Normal()])

    skew.ax.set_xlabel("Temperature (°C)", weight="bold")
    skew.ax.set_ylabel("Pressure (hPa)", weight="bold")
    # Axis labels: cyan letters with a black outline (matches the climate suite).
    skew.ax.xaxis.label.set_color(GLASS_ACCENT)
    skew.ax.yaxis.label.set_color(GLASS_ACCENT)
    skew.ax.xaxis.label.set_path_effects(TEXT_OUTLINE)
    skew.ax.yaxis.label.set_path_effects(TEXT_OUTLINE)
    skew.ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.4)
    for sp in skew.ax.spines.values():
        sp.set_color(GLASS_ACCENT); sp.set_linewidth(2.0)
    for lb in skew.ax.get_xticklabels() + skew.ax.get_yticklabels():
        lb.set_path_effects(TEXT_OUTLINE)
    if tm.any() or dm.any():
        leg = skew.ax.legend(loc="upper left", fontsize=8.5)
        style_glass_legend(leg)

    # --- right-hand glass info panel ---
    px, pw_, py, ph = 0.665, 0.312, 0.070, 0.815
    fig.add_artist(FancyBboxPatch((px, py), pw_, ph,
                   boxstyle="round,pad=0.006,rounding_size=0.014",
                   transform=fig.transFigure, facecolor=GLASS_FILL, alpha=0.78,
                   edgecolor=GLASS_ACCENT, linewidth=2.0, zorder=8))

    def _pos(pt):
        if not pt:
            return "—"
        s = _fmt_latlon(pt["lat"], pt["lon"])
        return f"{pt['t']:%H:%M:%S}Z  {s}" if pt.get("t") else s

    sfc = levs[0]
    q = lambda v, f=".0f", suf="": (f"{v:{f}}{suf}" if v is not None and
                                    np.isfinite(getattr(v, "magnitude", v)) else "—")
    rows = [
        ("DROP", f"OB {d['ob']:02d}   ({seq}/{total} this mission)"),
        ("Location", d.get("where") or "—"),
        ("Release", _pos(d.get("rel"))),
        ("Splash", _pos(d.get("spg"))),
        ("Dropped from", _release_level_str(float(p_data.min()))),
        ("", ""),
        ("Sfc pressure", f"{sfc['p']:.1f} hPa" if sfc["p"] > 800 else "—"),
        ("Sfc temp / dew", (f"{sfc['t']:+.1f} / " if np.isfinite(sfc["t"]) else "— / ")
         + (f"{sfc['td']:+.1f} °C" if np.isfinite(sfc["td"]) else "— °C")),
        ("Sfc wind", _fmt_wind((sfc["wdir"], sfc["wspd"]))
         if np.isfinite(sfc["wspd"]) else "—"),
        ("WL150 mean", _fmt_wind(d.get("wl150"))),
        ("MBL wind", _fmt_wind(d.get("mbl"))),
        ("DLM wind", _fmt_wind(d.get("dlm"))),
        ("", ""),
        ("SB CAPE", q(getattr(cape, "magnitude", None), ".0f", " J/kg")),
        ("SB CIN", q(getattr(cin, "magnitude", None), ".0f", " J/kg")),
        ("Precip water", q(getattr(pwat, "to", lambda *_: None)("mm").magnitude
                           if pwat is not None else None, ".1f", " mm")),
        ("LCL / Frz lvl", f"{q(getattr(lcl_p, 'magnitude', None), '.0f')} / "
                          f"{q(frz_p, '.0f')} hPa"),
        ("Levels", f"{len(levs)}  (winds {int(wm_mask.sum())})"),
    ]
    y = py + ph - 0.030
    for k, v in rows:
        if not k:
            y -= 0.012
            continue
        fig.text(px + 0.014, y, k, fontsize=9.5, fontweight="bold",
                 color=GLASS_ACCENT, va="top", path_effects=TEXT_OUTLINE, zorder=9)
        fig.text(px + 0.135, y, v, fontsize=9.5, fontweight="bold", color="white",
                 va="top", path_effects=TEXT_OUTLINE, zorder=9)
        y -= 0.0320

    try:
        _draw_hodograph(fig, p_all, wd_all, ws_all, px, pw_)
    except Exception as e:
        _dbg(f"drop OB{d['ob']:02d}: hodograph skipped ({e})")

    fig.text(0.977, 0.012,
             "Data: NOAA / USAF recon dropsonde (TEMP DROP) via NHC / IEM",
             fontsize=7.5, color=BYLINE_GRAY, ha="right", va="bottom", zorder=9)

    storm_disp = mi.storm.title() if mi.storm else "Unknown"
    when = d.get("time")
    title = (f"Dropsonde Skew-T — {storm_disp}  ·  {mi.callsign} {mi.mission_id}"
             + (f"  ·  {when:%d %b %H:%M}Z" if when else ""))
    try:
        frost_header(fig, title, x0=0.068, x1=0.977)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)

    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)   # skew diagram is busy → margins only
    if draw_map_watermark:
        try:
            draw_map_watermark(skew.ax)
        except Exception:
            pass
    tstr = f"{when:%Y%m%d_%H%M}Z" if when else f"ob{d['ob']:02d}"
    out = os.path.join(_mission_outdir(mi, out_dir),
                       f"recon_drop_{mi.slug}_ob{d['ob']:02d}_{tstr}.png")
    fig.savefig(out, dpi=160, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Generated {out}")
    return out


def _drop_arrays(d):
    p = np.array([r["p"] for r in d["levels"]], dtype=float)
    t = np.array([r["t"] for r in d["levels"]], dtype=float)
    td = np.array([r["td"] for r in d["levels"]], dtype=float)
    wd = np.array([r["wdir"] for r in d["levels"]], dtype=float)
    ws = np.array([r["wspd"] for r in d["levels"]], dtype=float)
    return p, t, td, wd, ws


def plot_recon_dropsheet(mi, out_dir=OUTPUT_DIR, max_cells=40):
    """Composite sheet: every dropsonde of a mission as a grid of mini
    skew-Ts on ONE page, all cells sharing a common frame/rotation so an eye
    drop reads directly against the environment drops beside it. Built for the
    G-IV synoptic missions (~30 sondes per flight)."""
    from metpy.plots import SkewT
    from metpy.units import units

    usable = [d for d in mi.drops if len(d.get("levels", [])) >= 4]
    if not usable:
        _dbg(f"{mi.key}: no decodable dropsondes for a composite sheet")
        return None
    if len(usable) > max_cells:
        _dbg(f"{mi.key}: sheet capped at newest {max_cells} of {len(usable)} drops")
        usable = usable[-max_cells:]
    n = len(usable)
    cols = max(2, math.ceil(math.sqrt(n * 1.25)))
    rows = math.ceil(n / cols)

    # --- common frame across every cell (same rules as the single skew-T) ---
    p_bot_all, p_top_all = 0.0, 1e9
    pool_t, pool_p = [], []
    for d in usable:
        p, t, td, _wd, ws = _drop_arrays(d)
        m = np.isfinite(t) | np.isfinite(td) | np.isfinite(ws)
        if not m.any():
            continue
        p_bot_all = max(p_bot_all, float(p[m].max()))
        p_top_all = min(p_top_all, float(p[m].min()))
        # Pool T fully, but floor Td at T-35 for the FIT so one bone-dry
        # spike (sensor-floor dewpoints) can't squeeze every cell -- drier
        # air deliberately exits the frame left, which reads as "very dry".
        td_fit = np.where(np.isfinite(t), np.maximum(td, t - 35.0), td)
        for arr in (t, td_fit):
            k = np.isfinite(arr)
            pool_t.append(arr[k]); pool_p.append(p[k])
    pool_t = np.concatenate(pool_t) if pool_t else np.array([20.0])
    pool_p = np.concatenate(pool_p) if pool_p else np.array([500.0])
    p_bot = min(1050.0, 25.0 * math.ceil((p_bot_all + 15.0) / 25.0))
    p_top = max(100.0, 25.0 * math.floor((p_top_all - 30.0) / 25.0))
    if p_bot - p_top < 150.0:
        p_top = max(100.0, p_bot - 150.0)
    rot = min(45.0, max(20.0, 45.0 * math.log10(p_bot / p_top) / 0.75))

    # --- figure geometry: cells sized in inches, height derived ---
    x0m, x1m, gx = 0.045, 0.988, 0.008
    top_m, bot_m, gy = 0.885, 0.050, 0.014
    cw = (x1m - x0m - (cols - 1) * gx) / cols
    fig_w = 17.0
    cell_h_in = (cw * fig_w) / 0.92
    fig_h = rows * cell_h_in / (top_m - bot_m - (rows - 1) * gy)
    fig_h = min(fig_h, 24.0)
    ch = (top_m - bot_m - (rows - 1) * gy) / rows
    fig = plt.figure(figsize=(fig_w, fig_h), facecolor=FIG_BG_COLOR)

    cells = []
    for i in range(n):
        r, c = divmod(i, cols)
        rect = [x0m + c * (cw + gx), top_m - (r + 1) * ch - r * gy, cw, ch]
        skew = SkewT(fig, rotation=rot, rect=rect, aspect="auto")
        skew.ax.set_facecolor(AXES_BG_COLOR)
        skew.ax.set_ylim(p_bot, p_top)
        cells.append(skew)

    # xlim fit on the first cell with the POOLED points; all cells share it.
    # eq depends on the xspan being solved for, so iterate to tolerance.
    xlim = (-35.0, 45.0)
    for _ in range(12):
        cells[0].ax.set_xlim(*xlim)
        tr, inv = cells[0].ax.transData, cells[0].ax.transData.inverted()
        y_bot = tr.transform((0.0, p_bot))[1]
        eq = [inv.transform((tr.transform((tv, pv))[0], y_bot))[0]
              for tv, pv in zip(pool_t, pool_p)]
        new = (math.floor(min(eq)) - 4.0, math.ceil(max(eq)) + 4.0)
        done = abs(new[0] - xlim[0]) < 0.5 and abs(new[1] - xlim[1]) < 0.5
        xlim = new
        if done:
            break

    thin_pe = [pe.withStroke(linewidth=2.6, foreground="black"), pe.Normal()]
    for i, (skew, d) in enumerate(zip(cells, usable)):
        ax = skew.ax
        ax.set_xlim(*xlim)
        p, t, td, wd, ws = _drop_arrays(d)
        ax.axvline(0, color="cyan", linestyle="--", linewidth=0.8, alpha=0.65)
        ax.grid(True, color=GRID_COLOR, linestyle=":", alpha=0.30, zorder=0)
        tmm, dmm = np.isfinite(t), np.isfinite(td)
        if tmm.any():
            skew.plot(p[tmm] * units.hPa, t[tmm] * units.degC, color="#FF6347",
                      linewidth=1.6, path_effects=thin_pe)
        if dmm.any():
            skew.plot(p[dmm] * units.hPa, td[dmm] * units.degC, color="#32CD32",
                      linewidth=1.5, path_effects=thin_pe)
        wmm = (np.isfinite(ws) & np.isfinite(wd) & (p <= p_bot) & (p >= p_top))
        if wmm.any():
            idx = np.where(wmm)[0][:: max(1, int(wmm.sum()) // 7)]
            th = np.deg2rad(wd[idx])
            skew.plot_barbs(p[idx] * units.hPa,
                            (-ws[idx] * np.sin(th)) * units.knots,
                            (-ws[idx] * np.cos(th)) * units.knots,
                            color="white", length=4.4, linewidth=0.8, xloc=0.93)
        for sp in ax.spines.values():
            sp.set_color(GLASS_ACCENT); sp.set_linewidth(1.0)
        ax.tick_params(labelsize=6.5)
        if i % cols != 0:
            ax.set_yticklabels([])
        if i + cols < n:                        # not the bottom cell of its column
            ax.set_xticklabels([])
        ax.set_xlabel(""); ax.set_ylabel("")
        for lb in ax.get_xticklabels() + ax.get_yticklabels():
            lb.set_path_effects(LINE_OUTLINE)

        when = d.get("time")
        is_eye = bool(d.get("where")) and ("CENTER" in d["where"] or "EYE" in d["where"])
        title = f"OB {d['ob']:02d}" + (f" · {when:%H:%M}Z" if when else "")
        if d.get("where"):
            title += f" · {d['where']}"
        ax.text(0.035, 0.965, title, transform=ax.transAxes, fontsize=7.3,
                fontweight="bold", color=("#FF3DFF" if is_eye else GLASS_ACCENT),
                ha="left", va="top", path_effects=LINE_OUTLINE, zorder=8)
        sfc = d["levels"][0]
        tag = f"{sfc['p']:.0f} hPa" if sfc["p"] > 800 else ""
        if np.isfinite(sfc["wspd"]):
            tag += f" · {sfc['wdir']:03.0f}/{sfc['wspd']:.0f}kt"
        if tag:
            ax.text(0.965, 0.028, tag, transform=ax.transAxes, fontsize=6.2,
                    fontweight="bold", color="#C8D2DC", ha="right", va="bottom",
                    path_effects=LINE_OUTLINE, zorder=8)

    storm_disp = mi.storm.title() if mi.storm else "Unknown"
    title = (f"Dropsonde Composite — {storm_disp}  ·  {mi.callsign} "
             f"{mi.mission_id}  ·  {n} drops")
    try:
        frost_header(fig, title, x0=x0m, x1=x1m, band_bottom=0.952, plate_h=0.038)
    except Exception:
        fig.suptitle(title, color="white", weight="bold", fontsize=15)
    fig.text(x1m, 0.918, _mission_subtitle(mi), ha="right", va="top", fontsize=9.5,
             color=GLASS_ACCENT, fontweight="bold", path_effects=LINE_OUTLINE)
    fig.text(x0m, 0.014, f"T (red) · Td (green) · common frame "
                         f"{p_bot:.0f}–{p_top:.0f} hPa · magenta title = eye/center drop",
             ha="left", va="bottom", fontsize=8.5, color=BYLINE_GRAY)
    # The old byline tail only where the header row does not already carry
    # the credit (the minimal look's "Chart by Evan J. Lane · FROSTBYTE").
    fig.text(x1m, 0.014, "Data: NOAA / USAF recon dropsondes (TEMP DROP) via NHC / IEM"
                         + ("" if fb_banner.lite()
                            else "  ·  created by: Evan J. Lane"),
             ha="right", va="bottom", fontsize=8.5, color=BYLINE_GRAY)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)   # multi-skew sheet → margins only
    if draw_map_watermark:
        try:
            draw_map_watermark(cells[0].ax, frac=0.16)
        except Exception:
            pass

    out = os.path.join(_mission_outdir(mi, out_dir),
                       f"recon_dropsheet_{mi.slug}_{mi.t1:%Y%m%d_%H%M}Z.png")
    fig.savefig(out, dpi=115, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Generated {out}")
    return out


def plot_recon_drops(mi, out_dir=OUTPUT_DIR, max_drops=8):
    """Render skew-Ts for a mission's dropsondes (newest `max_drops`; 0 = all)."""
    usable = [d for d in mi.drops if len(d.get("levels", [])) >= 4]
    if not usable:
        _dbg(f"{mi.key}: no decodable dropsondes")
        return []
    picked = usable
    if max_drops and len(usable) > max_drops:
        picked = usable[-max_drops:]
        _dbg(f"{mi.key}: rendering newest {max_drops} of {len(usable)} drops "
             f"(--max-drops 0 for all)")
    made = []
    for i, d in enumerate(picked, 1):
        try:
            p = plot_drop_skewt(mi, d, i, len(picked), out_dir=out_dir)
            if p:
                made.append(p)
        except Exception as e:
            _dbg(f"drop OB{d.get('ob', 0):02d} render failed: {e}")
    return made


# =============================================================================
#  CLI
# =============================================================================
def _resolve_window(args):
    """(t0, t1, year) for the archive scan from --date/--days/--year."""
    if args.date:
        d = datetime.strptime(args.date, "%Y%m%d").replace(tzinfo=UTC)
        return d - timedelta(days=1), d + timedelta(days=2), d.year
    now = datetime.now(UTC)
    if args.year and int(args.year) != now.year:
        # Whole archived season scan (bounded by list size, files are indexed).
        y = int(args.year)
        return (datetime(y, 1, 1, tzinfo=UTC), datetime(y, 12, 31, 23, 59, tzinfo=UTC), y)
    return now - timedelta(days=args.days), now + timedelta(hours=1), now.year


def cmd_status(args):
    """Is anything flying right now? Classifies recent missions by how long ago
    they last transmitted -- the 'should I even bother hitting Generate' check,
    so you don't have to guess whether a Hurricane Hunter is up. Renders nothing.

    Airborne/winding-down missions come from decoding a short recent window;
    the per-basin 'idle' age comes straight off the cached directory index, so
    'nothing flying' still tells you how long it's been even weeks between
    flights."""
    now = datetime.now(UTC)
    basins = ["atl", "epac"] if args.basin == "both" else [args.basin]
    lookback = max(int(args.hours), 1)
    t0, t1 = now - timedelta(hours=lookback), now + timedelta(hours=1)
    missions = collect_missions(basins, now.year, t0, t1,
                                with_vdms=not args.no_vdm)
    if args.storm:
        missions = [m for m in missions if storm_matches(m, args.storm)]

    active, recent = [], []
    for mi in missions:
        la = _mission_last_activity(mi)
        if not la:
            continue
        age = (now - la).total_seconds() / 60.0
        if age <= AIRBORNE_MAX_MIN:
            active.append((mi, age))
        elif age <= RECENT_MAX_MIN:
            recent.append((mi, age))
    active.sort(key=lambda r: r[1])
    recent.sort(key=lambda r: r[1])

    print(f"=== FrostByte recon status · {now:%Y-%m-%d %H:%M}Z "
          f"(scanned last {lookback} h) ===")

    def _line(glyph, mi, age, note):
        who = f"{mi.callsign}-{mi.mission_id}"
        where = " · ".join(x for x in (_atcf_id(mi), mi.storm)
                                if x and x != "UNKNOWN")
        st = mi.stats()
        extra = f"{st['n']} obs, {len(mi.vdms)} fixes"
        if mi.drops:
            extra += f", {len(mi.drops)} drops"
        tail = f"  ({note})" if note else ""
        print(f"{glyph} {who:12} {where:22} {_profile_short(mi):23} "
              f"last ob {_fmt_since(age):12} · {extra}{tail}")

    for mi, age in active:
        if mission_is_ground_check(mi):    # transmitting, but from the ramp
            _line("\U0001f7e0 ON DECK     ", mi, age, "ground check — launch pending?")
        else:
            _line("\U0001f7e2 AIRBORNE    ", mi, age,  # padded == "winding down"
                  "" if age <= 20 else "brief gap")
    for mi, age in recent:
        if mission_is_ground_check(mi):
            _line("\U0001f7e1 on deck     ", mi, age, "ground check went quiet")
        else:
            _line("\U0001f7e1 winding down", mi, age, "likely landing / RTB")

    covered = {mi.basin for mi, _ in active + recent}
    for basin in basins:
        if basin in covered:
            continue
        newest = None
        for key in ("hdob", "vdm", "drops"):
            fs = list_archive_files(BASIN_PRODUCTS[basin][key], now.year)
            if fs:
                stmp = _file_stamp(fs[-1])
                if stmp and (newest is None or stmp > newest):
                    newest = stmp
        age = (now - newest).total_seconds() / 60.0 if newest else None
        lbl = BASIN_PRODUCTS[basin]["label"]
        if age is None:
            print(f"⚪ {lbl}: no recon on file this season.")
        else:
            print(f"⚪ {lbl}: nothing airborne — last activity "
                  f"{_fmt_since(age)}.")

    n_a, n_r = len(active), len(recent)
    if n_a:
        verdict = (f"{n_a} aircraft airborne now"
                   + (f", {n_r} winding down" if n_r else ""))
    elif n_r:
        verdict = f"no aircraft airborne; {n_r} just landed / winding down"
    else:
        verdict = "no active recon right now"
    print(f"\nVerdict: {verdict}.")
    top = active + recent
    top_key = (f"{top[0][0].callsign}-{top[0][0].mission_id}" if top else "-")
    print(f"STATUS active={n_a} recent={n_r} top={top_key}")
    # Same picker menu `list` emits, for the flights this scan decoded — the
    # GUI's mission dropdown fills itself off the Check Active button too, so
    # you don't have to scan the archive twice to plot what it just found.
    for mi, _age in active + recent:
        print(f"MISSION {mi.key}|{mission_pick_label(mi)}")

    # Scheduled sorties from the Tropical Cyclone Plan of the Day (what's coming,
    # not just what's up now). Non-fatal -- a plan-fetch hiccup must not sink the
    # live-activity readout above.
    if not getattr(args, "no_tcpod", False):
        try:
            txt = fetch_latest_tcpod(now.year)
        except Exception as e:
            _dbg(f"TCPOD fetch failed ({e})")
            txt = None
        if txt:
            try:
                print()
                for ln in _tcpod_summary_lines(parse_tcpod(txt), basins,
                                               fetch_current_storm_names()):
                    print(ln)
            except Exception as e:
                _dbg(f"TCPOD parse failed ({e}); scheduled section omitted")
                print("(scheduled-flight plan could not be parsed)")
        else:
            print("\n(scheduled-flight plan unavailable right now)")
    return 0


def cmd_tcpod(args):
    """Just the SCHEDULED sorties from the Tropical Cyclone Plan of the Day --
    one product fetch, no HDOB decode, so it's near-instant. Honors --basin."""
    now = datetime.now(UTC)
    basins = ["atl", "epac"] if args.basin == "both" else [args.basin]
    txt = fetch_latest_tcpod(now.year)
    if not txt:
        print("SCRIPT FAILED: could not reach the Tropical Cyclone Plan of the "
              "Day (NHC archive + AFOS mirror both unavailable). Try again.")
        return 1
    tc = parse_tcpod(txt)
    if tc.get("issued"):
        print(f"Plan of the Day issued {tc['issued']}")
    for ln in _tcpod_summary_lines(tc, basins, fetch_current_storm_names()):
        print(ln)
    return 0


def cmd_list(args):
    t0, t1, year = _resolve_window(args)
    basins = ["atl", "epac"] if args.basin == "both" else [args.basin]
    missions = collect_missions(basins, year, t0, t1, with_vdms=not args.no_vdm)
    missions = [m for m in missions if storm_matches(m, args.storm)]
    if not missions:
        print(f"No recon missions found ({', '.join(basins)}, "
              f"{t0:%Y-%m-%d} → {t1:%Y-%m-%d}"
              + (f", storm '{args.storm}'" if args.storm else "") + ").")
        return 0
    print(f"{'#':>2} {'basin':5} {'aircraft':6} {'mission':7} {'storm':12} "
          f"{'profile':9} {'start':16} {'end':11} {'obs':>4} {'maxFL':>6} "
          f"{'maxSFMR':>7} {'minSLP':>7} {'fixes':>5} {'drops':>5}")
    for i, mi in enumerate(missions):
        st = mi.stats()
        fl = f"{st['max_fl']['v']:.0f}" if st["max_fl"] else "--"
        sf = f"{st['max_sfmr']['v']:.0f}" if st["max_sfmr"] else "--"
        mp = f"{st['min_psfc']['v']:.1f}" if st["min_psfc"] else "--"
        prof = _PROFILE_ABBR.get(mission_profile(mi)["kind"], "recon")
        print(f"{i:>2} {mi.basin:5} {mi.callsign:6} {mi.mission_id:7} "
              f"{mi.storm[:12]:12} {prof:9} {mi.t0:%Y-%m-%d %H:%M} "
              f"{mi.t1:%m-%d %H:%M} {st['n']:>4} {fl:>6} {sf:>7} {mp:>7} "
              f"{len(mi.vdms):>5} {len(mi.drops):>5}")
    print(f"\n(plot one with: tc_recon.py plot --mission <aircraft>-<mission> "
          f"[--date YYYYMMDD]; --mission all does every one; default = newest)")
    # Machine-readable picker menu, newest first -- the GUI's mission dropdown
    # reads these and nothing else off this command.
    for mi in reversed(missions):
        print(f"MISSION {mi.key}|{mission_pick_label(mi)}")
    return 0


def _render_mission(mi, args):
    """Render the requested product(s) for ONE mission.

    Returns (paths, why): `why` explains an empty list -- a fix-only flight has
    no sondes to draw, which is a fact about the sortie rather than a failure,
    and matters when we're walking every mission in the window and must not let
    one dry flight sink the run."""
    made, why = [], None
    if args.product in ("both", "live", "map", "all"):
        p = plot_recon_map(mi, out_dir=args.outdir,
                           full_track=getattr(args, "full_track", False))
        if p:
            made.append(p)
    if args.product in ("both", "live", "ts", "all"):
        p = plot_recon_timeseries(mi, out_dir=args.outdir,
                                  full_track=getattr(args, "full_track", False))
        if p:
            made.append(p)
    if args.product in ("closeup", "live", "all"):
        p = plot_recon_closeup(mi, out_dir=args.outdir,
                               minutes=getattr(args, "closeup_minutes",
                                               CLOSEUP_MINUTES))
        if p:
            made.append(p)
        elif args.product == "closeup":
            why = "has no window to close in on (ground check or too few obs)"
    if args.product in ("drops", "all"):
        drops = plot_recon_drops(mi, out_dir=args.outdir,
                                 max_drops=args.max_drops)
        made += drops
        if args.product == "drops" and not drops:
            why = "transmitted no decodable dropsondes"
    if args.product in ("sheet", "all"):
        p = plot_recon_dropsheet(mi, out_dir=args.outdir)
        if p:
            made.append(p)
        elif args.product == "sheet":
            why = "transmitted no decodable dropsondes to compose a sheet from"
    if not made and why is None:
        why = (f"decoded ({mi.stats()['n']} obs) but no product could be "
               f"rendered")
    return made, why


def cmd_plot(args):
    t0, t1, year = _resolve_window(args)
    basins = ["atl", "epac"] if args.basin == "both" else [args.basin]
    missions = collect_missions(basins, year, t0, t1, with_vdms=not args.no_vdm)
    missions = [m for m in missions if storm_matches(m, args.storm)]
    # --mission: a key picks one flight, 'all' takes every flight in the window
    # (three or four aircraft are commonly up at once, and "the newest" is a
    # coin toss between them), and nothing keeps the old newest-only default.
    want = (args.mission or "").strip().upper().replace("_", "-")
    plot_all = want in ("ALL", "*", "EVERY")
    named = bool(want) and not plot_all and want not in ("NEWEST", "LATEST")
    if named:
        missions = [m for m in missions if m.key == want]
        if not missions:
            print(f"SCRIPT FAILED: mission '{args.mission}' not found in the "
                  f"scan window ({t0:%Y-%m-%d} → {t1:%Y-%m-%d}). "
                  f"Run 'tc_recon.py list' to see what's there.")
            return 1
    if not missions:
        window = (f"{', '.join(basins)}, {t0:%Y-%m-%d} → {t1:%Y-%m-%d}"
                  + (f", storm '{args.storm}'" if args.storm else ""))
        if _UNREAD["listings"] or _UNREAD["files"]:
            # Could not look, which is not the same as nothing there.
            print(f"SCRIPT FAILED: the NHC recon archive could not be read "
                  f"({window}; {len(_UNREAD['listings'])} listing(s) and "
                  f"{_UNREAD['files']} file(s) unavailable).")
            return 1
        print(f"No recon missions found ({window}). No aircraft has flown in "
              f"that window, so there is nothing to plot — try --days 7, "
              f"--date YYYYMMDD for an archived flight, or 'list' mode.")
        # The line that keeps the exit code below from reading as a failure
        # on a job card or in a scheduled batch log: the GUI's ScriptRunner
        # and fb_batch both watch for it. The auto-build needs no line -- it
        # reads the code (fb_trop_auto.outcome) -- so the two paths say the
        # same thing in the same words.
        print(f"NOTHING_TO_MAKE {NOTHING_SAID}", flush=True)
        return EXIT_NO_FLIGHTS

    # 'all', or a named id whose legs got split at a >6 h gap (training ids like
    # WXWXE come back flight after flight), gives several targets; bare default
    # is the newest by last ob -- among missions that actually FLEW. A crew
    # running ground checks on the ramp transmits newer HDOBs than the flight
    # that just worked the storm, and "the newest" must not hand the rota a
    # chart of the ramp while the real pattern sits one mission back.
    if plot_all or named:
        targets = list(missions)
    else:
        flew = [m for m in missions if not mission_is_ground_check(m)]
        if flew and flew[-1] is not missions[-1]:
            print(f"Note: newest transmissions are {missions[-1].key} ground "
                  f"checks (aircraft on deck); plotting the newest flight.")
        targets = [flew[-1] if flew else missions[-1]]
    if len(targets) > 1:
        print(f"Rendering {len(targets)} recon mission(s): "
              + ", ".join(m.key for m in targets))
    made_all, skipped = [], []
    for mi in targets:
        st = mi.stats()
        _dbg(f"selected {mi.key} into {mi.storm} — {st['n']} obs, "
             f"{mi.t0:%Y-%m-%d %H:%M}Z → {mi.t1:%H:%M}Z, {len(mi.vdms)} fixes, "
             f"{mi.n_files} HDOB file(s)")
        made, why = _render_mission(mi, args)
        if not made:
            if len(targets) == 1:               # one flight asked for, one told
                print(f"SCRIPT FAILED: mission {mi.key} {why}.")
                return 1
            skipped.append((mi, why))
            continue
        made_all += made
        if len(targets) > 1:
            print(f"— {mi.key} ({mi.storm}): {len(made)} product(s).")
    for mi, why in skipped:
        print(f"Note: {mi.key} ({mi.storm}) skipped — {why}.")
    if not made_all:
        print(f"SCRIPT FAILED: none of the {len(targets)} mission(s) in the "
              f"window produced a '{args.product}' product.")
        return 1
    if len(targets) == 1:
        mi = targets[0]
        print(f"Success: recon {mi.callsign} {mi.mission_id} ({mi.storm}) — "
              f"{len(made_all)} product(s).")
    else:
        print(f"Success: recon {len(targets) - len(skipped)} of "
              f"{len(targets)} mission(s) — {len(made_all)} product(s).")
    for p in made_all:
        print(f"Saved: {os.path.abspath(p)}")
    return 0


def _main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte Hurricane Hunter recon products (HDOB/VDM).")
    sub = ap.add_subparsers(dest="mode", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--basin", choices=["atl", "epac", "both"], default="both")
    common.add_argument("--storm", default="", help="filter: name (ERIN), ATCF id "
                        "(AL05/EP052026), or callsign")
    common.add_argument("--days", type=int, default=4,
                        help="lookback window in days (default 4)")
    common.add_argument("--date", default=None,
                        help="YYYYMMDD: scan that date ±1 day (archived flights)")
    common.add_argument("--year", default=None,
                        help="scan a whole archived season (e.g. 2025)")
    common.add_argument("--no-vdm", action="store_true",
                        help="skip vortex-message + dropsonde fetch (faster)")
    p_list = sub.add_parser("list", parents=[common],
                            help="inventory recon missions in the window")
    p_status = sub.add_parser("status", parents=[common],
                              help="is anything flying right now? (renders "
                                   "nothing -- the pre-flight 'do I bother' check)")
    p_status.add_argument("--hours", type=int, default=6,
                          help="look-back window for the activity scan "
                               "(default 6)")
    p_status.add_argument("--no-tcpod", action="store_true",
                          help="skip the scheduled-flights (TCPOD) section")
    sub.add_parser("tcpod", parents=[common],
                   help="scheduled recon sorties only (Tropical Cyclone Plan "
                        "of the Day; no HDOB decode, near-instant)")
    p_plot = sub.add_parser("plot", parents=[common],
                            help="render products for one mission, or all of "
                                 "them (default newest)")
    p_plot.add_argument("--mission", default=None,
                        help="CALLSIGN-MISSIONID, e.g. NOAA2-0805A; 'all' for "
                             "every mission in the window, 'newest' (default) "
                             "for the last one to transmit")
    p_plot.add_argument("--product",
                        choices=["both", "map", "ts", "closeup", "live", "drops",
                                 "sheet", "all"],
                        default="both",
                        help="both = map+series; closeup = close-in of the "
                             "aircraft's last half hour; live = map+series+"
                             "closeup (what the rota builds); drops = per-drop "
                             "skew-Ts; sheet = all-drops composite page; "
                             "all = everything")
    p_plot.add_argument("--closeup-minutes", type=int, default=CLOSEUP_MINUTES,
                        help="how many minutes of obs the close-in covers "
                             f"(default {CLOSEUP_MINUTES})")
    p_plot.add_argument("--max-drops", type=int, default=8,
                        help="max dropsonde skew-Ts to render, newest first "
                             "(0 = all; default 8)")
    p_plot.add_argument("--full-track", action="store_true",
                        help="frame the map + time series on the whole flight "
                             "including the transit legs (default frames the "
                             "tasked pattern)")
    p_plot.add_argument("--outdir", default=OUTPUT_DIR)
    args = ap.parse_args(argv)
    try:
        if args.mode == "list":
            return cmd_list(args)
        if args.mode == "status":
            return cmd_status(args)
        if args.mode == "tcpod":
            return cmd_tcpod(args)
        return cmd_plot(args)
    except requests.RequestException as e:
        print(f"SCRIPT FAILED: network error talking to the NHC recon archive: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(_main())
