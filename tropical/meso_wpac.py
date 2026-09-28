#!/usr/bin/env python3
"""
FrostByte MESOSCALE MODEL VIEWER -- storm-centered hurricane-model fields
==========================================================================
COAMPS-style product suite from the PUBLIC hurricane models on NOMADS (Navy
COAMPS-TC grids are not publicly served). Storm-centered floater frames in the
sat.py style, for the analysis and every forecast hour of a chosen run, with
sat.py-compatible animation output (numbered frames + MP4 + the ANIM_* protocol
lines the FrostByte GUI's scrub-bar flip-player consumes).

MODELS   hfsa / hfsb  : HAFS-A / HAFS-B storm nest (~2 km), taus 0-126 (3-h)
         hwrf / hmon  : legacy HWRF / HMON storm core (best-effort templates)
         Append '-parent' to any model key (hfsa-parent, hwrf-parent, ...) for
         the PARENT/synoptic domain: prefers the coarse outer-domain files
         (HAFS parent.atm / HWRF synoptic.0p125 / HMON d1.0p20) and renders a
         fixed ~35-deg-wide storm-centered view instead of the tight floater.
PRODUCTS (key -> what you get)
         mslp_wind10  : sfc MSLP + 10-m wind
         mslp_pwat    : sfc MSLP + precipitable water
         radar        : simulated radar (composite reflectivity) + MSLP
         rh_700_300   : 700-300 mb mean relative humidity + 500-mb heights
         h850_700_wind: 850/700-mb heights + 850-mb wind
         vort         : 850-mb vorticity + Z850/Z500 + winds
         sim_ir       : simulated IR brightness temperature (best-effort)
         thetae_850   : 850-mb theta-e + MSLP            (thermodynamic)
         cape         : surface-based CAPE + MSLP        (thermodynamic)
         xsect        : storm-centered W-E cross section (RH fill, theta-e)

USAGE
  python3 meso_wpac.py cycles WP092026 hfsa
  python3 meso_wpac.py plot   WP092026 hfsa mslp_wind10 2026070406 48
  python3 meso_wpac.py plot   WP092026 hfsa-parent mslp_wind10 2026070406 6
  python3 meso_wpac.py anim   WP092026 hfsa radar       2026070406 6 8 24-96
  python3 meso_wpac.py fan    WP092026 hfsa radar       latest 0-126/6
                              (one PNG per hour, named by hour -- the Tropical
                               Models page's pre-built stack; see fan())
                              (storm    model product    cycle  step fps [range])
  All four models run to F126 (5.25 days), 3-hourly output. The optional range
  token slices the loop: '0-63' first half, '63-126' second half, '24-96' custom.
GRIB decode needs cfgrib (pip install cfgrib eccodes) or pygrib.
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
import fb_nomads
# --- end FrostByte paths ---
import re
import shutil
import warnings
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import matplotlib.image as mpimg
from matplotlib.lines import Line2D
import cartopy.crs as ccrs
import cartopy.feature as cfeature
import requests
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
import urllib3
import fb_softfail            # records a layer this file draws but loses

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
# Computed, not created: every writer below makes the folder before it saves,
# and a module that is merely imported (a lane, the GUI) must not leave an
# empty <script>/<today>/ in the output tree. See fb_paths.output_dir.
OUTPUT_DIR = fb_paths.output_dir(create=False)

# ---- FrostByte chrome: reuse sat.py's helpers when importable --------------------------
try:
    from sat import (_frost_title_header, _style_map_frame, _find_ffmpeg,
                     GLASS_ACCENT, GLASS_FILL, TEXT_OUTLINE)
except Exception:
    GLASS_ACCENT, GLASS_FILL = '#00BFFF', '#222A35'
    TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()]

    def _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0):
        try:
            ax.spines['geo'].set_edgecolor(color); ax.spines['geo'].set_linewidth(lw)
        except Exception:
            try:
                ax.outline_patch.set_edgecolor(color); ax.outline_patch.set_linewidth(lw)
            except Exception:
                pass

    def _frost_title_header(ax, title_top, title_bottom, badge="FROSTBYTE"):
        fig = ax.figure
        fig.text(0.055, 0.968, title_top, color='white', weight='bold', fontsize=15,
                 ha='left', va='center', path_effects=TEXT_OUTLINE)
        if title_bottom:
            fig.text(0.055, 0.938, title_bottom, color=GLASS_ACCENT, weight='bold',
                     fontsize=11, ha='left', va='center', path_effects=TEXT_OUTLINE)
        # FrostByte emblem top-right (right edge flush with the map frame) with
        # the quiet creator credit tucked in the gap under it, above the frame.
        # Guarded import: a missing emblem must never kill a meso render.
        pos = ax.get_position()
        try:
            from obs_meteogram import resolve_badge_icon
            _icon = resolve_badge_icon()
        except Exception:
            _icon = None
        if _icon is not None:
            fw, fh = fig.get_size_inches()
            size = 0.062
            w = size * fh / fw
            iax = fig.add_axes([pos.x1 - w, 0.985 - size, w, size], zorder=13)
            iax.imshow(_icon, interpolation='antialiased')
            iax.axis('off')
            iax.patch.set_alpha(0.0)
        fig.text(pos.x1, pos.y1 + 0.004, "created by: Evan J. Lane",
                 color='#9AA0A6', fontsize=7.5, ha='right', va='bottom', zorder=13)

    def _find_ffmpeg():
        exe = shutil.which('ffmpeg')
        if exe:
            return exe
        try:
            import imageio_ffmpeg
            return imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:
            return None


# ---- storm id / fix helpers -------------------------------------------------------------
_ATCF_LETTER = {'WP': 'w', 'AL': 'l', 'EP': 'e', 'CP': 'c', 'SH': 'p', 'IO': 'a'}

# ---- the in-app look -------------------------------------------------------
# FB_LITE=1 (fb_banner.LITE) is the look of a chart read INSIDE the app: one
# row of text and a hairline, no broadcast plate, emblem, byline, data bar or
# watermark. The Tropical Models page's rota renders every frame this way
# (Evan, 2026-09-18, of the Charts page's look: "i'd like this theme to be the
# default within the app for those models, and then people can make the
# broadcast version separately"); a Generate from the launcher is that
# broadcast version and takes the plate as before.
try:
    import fb_banner as _fb_banner
except Exception:
    _fb_banner = None


def _lite():
    try:
        return bool(_fb_banner is not None and _fb_banner.lite())
    except Exception:
        return False


_TITLE_HOUR = re.compile(r'\bF(\d{3})\b')


def _hour_to_blue_row(title_top, title_bottom):
    """Move the frame's hour out of the white title and into the blue row.

    The title ended "(F048)" and the row under it read "init 06z Sep 19 ·
    valid 1800Z Sep 20" -- the hour in the big white type, the times it
    belongs with in the small blue type beside it. Evan, 2026-09-19: "i
    decided to put the forecast hour in the blue text part, can you remove it
    from the white text part of the title". So it goes where the rest of the
    clock is, written FHxxx the way the CONUS family's minimal header writes
    it (weather_maps.draw_glass_map_header), and straight after the init it is
    counted from. An analysis frame is tagged "(analysis)", carries no F###,
    and comes back untouched.
    """
    m = _TITLE_HOUR.search(title_top or '')
    if not m or _fb_banner is None:
        return title_top, title_bottom
    bits = [b for b in (title_bottom or '').split(' \u00b7 ') if b.strip()]
    bits.insert(1 if bits else 0, f"FH{m.group(1)}")
    return _fb_banner.strip_forecast_hour(title_top), ' \u00b7 '.join(bits)


def _header(ax, title_top, title_bottom):
    """The plate, or in the in-app look the slim row: title left, init/valid
    right, aligned to the map's own edges."""
    if not _lite():
        return _frost_title_header(ax, title_top, title_bottom)
    fig = ax.figure
    try:
        fig.canvas.draw()                  # settle cartopy's box first
    except Exception:
        pass
    pos = ax.get_position()
    title_top, title_bottom = _hour_to_blue_row(title_top, title_bottom)
    return _fb_banner.draw_lite_banner(fig, title_top, title_bottom, pos.x0, pos.x1, brand=_fb_banner.LITE_BRAND)


def _storm_sid(storm_id):
    m = re.match(r'([A-Za-z]{2})(\d{2})(\d{4})', storm_id or '')
    if not m:
        raise ValueError(f"bad storm id {storm_id!r} (use e.g. WP092026)")
    return f"{m.group(2)}{_ATCF_LETTER.get(m.group(1).upper(), 'w')}"

_FG_CACHE = {}

def _geo_labels():
    """tropical_wpac's gazetteer layer (cyan countries/cities/islands with collision
    fences), reused on the meso charts so every FrostByte map shares one geography."""
    try:
        from tropical_wpac import draw_geo_labels
        return draw_geo_labels
    except Exception as e:
        print(f"[DEBUG] geo labels unavailable ({e})")
        return None


def _first_guess(storm_id):
    """(lat, lon, name) from tropical_wpac's RAL probes; (None, None, id) if unreachable.
    Cached per process so a frame render costs ONE b-deck fetch, not several."""
    if storm_id in _FG_CACHE:
        return _FG_CACHE[storm_id]
    try:
        import tropical_wpac as tw
        bd = tw._fetch_ral_bdeck(storm_id)
        if bd is not None:
            nm = (bd.get('name') or storm_id).upper()
            _FG_CACHE[storm_id] = (float(bd['lat'][-1]), float(bd['lon'][-1]), nm)
            return _FG_CACHE[storm_id]
        vt = tw._fetch_ral_tcvitals(storm_id)
        if vt is not None:
            _FG_CACHE[storm_id] = (float(vt['lat']), float(vt['lon']),
                                   (vt.get('name') or storm_id).upper())
            return _FG_CACHE[storm_id]
    except Exception as e:
        print(f"[DEBUG] fix probes unavailable ({e}).")
    _FG_CACHE[storm_id] = (None, None, storm_id.upper())
    return _FG_CACHE[storm_id]


# ---- model registry ----------------------------------------------------------------------
# Every 'files' callable returns candidate GRIB names FINEST-FIRST for the storm
# domain; domain='parent' flips the order so the coarse outer-domain file is
# preferred (with the nest kept as a graceful fallback, probing prints which won).
def _hafs_files(kind):
    def files(sid, name, cyc, tau, domain='storm'):
        cand = [f"{sid}.{cyc:%Y%m%d%H}.{kind}.storm.atm.f{tau:03d}.grb2",
                f"{sid}.{cyc:%Y%m%d%H}.{kind}.parent.atm.f{tau:03d}.grb2"]
        return cand[::-1] if domain == 'parent' else cand
    return files

def _hwrf_files(sid, name, cyc, tau, domain='storm'):
    # HWRF grids (finest first): core 0.02deg, storm 0.06deg, synoptic 0.125deg
    nm = (name or 'invest').lower()
    cand = [f"{nm}{sid}.{cyc:%Y%m%d%H}.hwrfprs.core.0p015.f{tau:03d}.grb2",   # 2026 build (seen live)
            f"{nm}{sid}.{cyc:%Y%m%d%H}.hwrfprs.core.0p02.f{tau:03d}.grb2",
            f"{nm}{sid}.{cyc:%Y%m%d%H}.hwrfprs.storm.0p06.f{tau:03d}.grb2",
            f"{nm}{sid}.{cyc:%Y%m%d%H}.hwrfprs.synoptic.0p125.f{tau:03d}.grb2"]
    return cand[::-1] if domain == 'parent' else cand

def _hmon_files(sid, name, cyc, tau, domain='storm'):
    # HMON grids use d1/d2/d3 DOMAIN tokens (per NOAA's HMON service notice):
    # d3 = inner core 0.02deg, d2 = 0.06deg, d1 = 75x75deg at 0.20deg.
    nm = (name or 'invest').lower()
    cand = [f"{nm}{sid}.{cyc:%Y%m%d%H}.hmonprs.d3.0p02.f{tau:03d}.grb2",
            f"{nm}{sid}.{cyc:%Y%m%d%H}.hmonprs.d2.0p06.f{tau:03d}.grb2",
            f"{nm}{sid}.{cyc:%Y%m%d%H}.hmonprs.d1.0p20.f{tau:03d}.grb2"]
    return cand[::-1] if domain == 'parent' else cand

MODELS = {
    'hfsa': dict(label='HAFS-A', filt='filter_hfsa.pl', tree='hfsa', max_tau=126,
                 step=3, files=_hafs_files('hfsa')),
    'hfsb': dict(label='HAFS-B', filt='filter_hfsb.pl', tree='hfsb', max_tau=126,
                 step=3, files=_hafs_files('hfsb')),
    'hwrf': dict(label='HWRF', filt='filter_hwrf.pl', tree='hwrf', max_tau=126,
                 step=3, files=_hwrf_files),
    'hmon': dict(label='HMON', filt='filter_hmon.pl', tree='hmon', max_tau=126,
                 step=3, files=_hmon_files),
}

def _split_model(tok):
    """'hfsa-parent' / 'hfsa_parent' -> ('hfsa', 'parent'); plain keys -> (key, 'storm').
    The GUI/CLI can therefore expose parent views as ordinary extra model entries."""
    t = tok.lower().replace('_', '-')
    if t.endswith('-parent'):
        return t[:-len('-parent')], 'parent'
    return t, 'storm'

def _recent_cycles(n=10):
    now = datetime.now(timezone.utc)
    c0 = now.replace(minute=0, second=0, microsecond=0, hour=(now.hour // 6) * 6)
    return [c0 - timedelta(hours=6 * k) for k in range(n)]

# Plain per-request calls with tropical_wpac's PROVEN header set (UA + Accept).
# A shared keep-alive Session was tried here and NOMADS's front end rejected the
# listings while fresh requests from the same box sailed through -- do not "optimize"
# this back into a Session.
_HDRS = {'User-Agent': 'Mozilla/5.0', 'Accept': 'text/html,text/plain,*/*'}

# NOMADS enforces a hard request-rate limit (~120 hits/min) and temporarily BLOCKS
# clients that exceed it -- which shows up as 403 on everything, exactly like an
# auth problem. Defenses: (1) every hit books a slot in fb_nomads' machine-wide
# budget -- this module's old 0.6 s spacing (100/min) kept THIS process under the
# limit, but a fan lane beside the GEFS ensemble put the IP well over it; (2) a
# circuit breaker stops all probing after a few consecutive 403s with ONE clear
# banner, instead of extending the block by hammering on.
_f403 = [0]
_blocked = [False]

def _throttle():
    fb_nomads.acquire()

_akamai_403_is_404 = [False]

def _note_status(code):
    # NOMADS fronts its archive with Akamai, and Akamai answers 403 (not 404!) for
    # NONEXISTENT paths -- confirmed live 2026-07-04 ('Server: AkamaiGHost' on a 403
    # for a dir absent from the parent listing). So 403s are AMBIGUOUS: probe a
    # known-good root once before ever concluding this client is blocked.
    if code == 403:
        if _akamai_403_is_404[0]:
            return
        _f403[0] += 1
        if _f403[0] >= 4 and not _blocked[0]:
            try:
                _throttle()
                pr = requests.get("https://nomads.ncep.noaa.gov/pub/data/nccf/com/",
                                  headers=_HDRS, timeout=10, verify=False)
                if pr.status_code == 200:
                    _akamai_403_is_404[0] = True
                    _f403[0] = 0
                    print("[DEBUG] note: NOMADS/Akamai answers 403 for nonexistent "
                          "paths; this client is NOT blocked -- treating 403 as "
                          "'not found' from here on.")
                    return
            except Exception:
                pass
            _blocked[0] = True
            print("[DEBUG] *** NOMADS is refusing even known-good paths (HTTP 403): "
                  "this client/IP appears genuinely blocked. Blocks usually clear "
                  "within ~15-60 min. Aborting further NOMADS probes this run. ***")
    elif code is not None and code < 500:
        _f403[0] = 0                  # any non-403 answer proves we're not blocked

class _Refused:
    status_code, text, content = 403, '', b''
    headers = {}

_REDIR_SEEN = set()

def _get(url, timeout, extra=None, params=None):
    if _blocked[0]:
        return _Refused()
    _throttle()
    r = requests.get(url, headers={**_HDRS, **(extra or {})},
                     timeout=timeout, verify=False, params=params)
    _note_status(r.status_code)
    if 300 <= r.status_code < 400:
        # requests follows well-formed redirects itself, so ENDING on a 3xx means the
        # Location header is missing or malformed. NOMADS's front end pads header
        # values with trailing whitespace (seen live via curl's h2 validator), which
        # can break auto-following -- strip, resolve, and follow ONCE ourselves,
        # logging the target so a tree migration shows up in plain sight.
        loc = (r.headers.get('Location') or '').strip()
        if loc:
            dest = urljoin(url, loc)
            if dest not in _REDIR_SEEN:
                _REDIR_SEEN.add(dest)
                print(f"[DEBUG] NOMADS redirect: {url} -> {dest}")
            _throttle()
            r = requests.get(dest, headers={**_HDRS, **(extra or {})},
                             timeout=timeout, verify=False, params=params)
            _note_status(r.status_code)
        elif url not in _REDIR_SEEN:
            _REDIR_SEEN.add(url)
            print(f"[DEBUG] NOMADS answered {r.status_code} with NO Location for "
                  f"{url} (front-end fault; nothing to follow).")
    return r

# What the last list_cycles() could tell: HEADs asked, and how many got an
# ANSWER (200, or the 403/404 that mean "no such file"). A probe where none
# did is "could not look", not "no run" -- a NOMADS outage used to print
# 'CYCLES none' like a storm the model does not run, and the Tropical Models
# rota filed both as a failure.
_HEADS = {"asked": 0, "answered": 0}

# The exit code and line for "no run of this model for this storm is posted"
# (the tc_recon / tc_diagnostics contract; see fb_trop_auto.EXIT_NOTHING): a
# finished run with nothing to make. HAFS-B did not run on invest EP91 at all
# (2026-09-28), and the rota asked every half hour, logging a failure each time.
EXIT_NOTHING = 10
NOTHING_SAID = "no run of this model is posted for this storm"


def _head_ok(url):
    _HEADS["asked"] += 1
    if _blocked[0]:
        return False
    for _try in range(3):
        try:
            _throttle()
            r = requests.head(url, headers=_HDRS, timeout=8, verify=False)
            _note_status(r.status_code)
            if 300 <= r.status_code < 400:
                loc = (r.headers.get('Location') or '').strip()
                if loc:                   # repair padded/odd Location and follow once
                    _throttle()
                    r = requests.head(urljoin(url, loc), headers=_HDRS,
                                      timeout=8, verify=False)
                    _note_status(r.status_code)
            if r.status_code == 200:
                _HEADS["answered"] += 1
                return True
            if r.status_code in (403, 404):
                _HEADS["answered"] += 1
                return False              # definitive miss (Akamai 403s absent paths)
        except Exception:
            pass
        time.sleep(0.8)
    return False

def list_cycles(storm_id, model):
    """Probe NOMADS (cheap HEADs on the raw f000 files) for cycles that actually ran
    this storm. Prints a machine-parseable 'CYCLES a,b,c' line for the GUI."""
    md = MODELS[model]
    sid = _storm_sid(storm_id)
    _, _, name = _first_guess(storm_id)
    _HEADS.update(asked=0, answered=0)
    hits = []
    for cyc in _recent_cycles():
        found = False
        if model in ('hwrf', 'hmon'):
            # crawl-based: pairs from a real listing are PROOF the f000 exists (no
            # probe needed); only unverified name-guess fallbacks get a HEAD check.
            cands, verified = _legacy_candidates(model, cyc, sid, 0, name)
            found = bool(cands) if verified else \
                any(_head_ok(base + fn) for base, fn in cands)
            if found:
                hits.append(cyc)
            continue
        for base in _raw_bases(model, cyc, sid, name):
            for fn in md['files'](sid, name, cyc, 0):
                if _head_ok(base + fn):
                    hits.append(cyc); found = True
                    break
            if found:
                break
    hits = sorted(set(hits), reverse=True)
    if not hits and cycles_unknown():
        # No CYCLES line: both of the GUI's probes read "no line and a
        # non-zero exit" as a failed probe, which is what this is.
        print(f"NOMADS did not answer any of {_HEADS['asked']} cycle probes, "
              f"so whether {storm_id} has a {model} run is unknown.",
              file=sys.stderr, flush=True)
        return hits
    print("CYCLES " + (",".join(f"{c:%Y%m%d%H}" for c in hits) if hits else "none"), flush=True)
    return hits


def cycles_unknown():
    """Did the last list_cycles() ask NOMADS and hear nothing back? (A crawl
    of the legacy models asks no HEADs, and its listing is its answer.)"""
    return _HEADS["asked"] > 0 and _HEADS["answered"] == 0


# ---- product registry --------------------------------------------------------------------
# each product: label, grib-filter params (vars + levels), and a renderer key
# Every product carries PRMSL so the red star is the model's SURFACE low. The
# upper-air products used to fetch none, and _center_from fell back to the middle
# of the download box -- the current fix, not the model storm -- while the legend
# still said "min SLP". Optional: one record, never fails the completeness gate.
_SLP_FOR_STAR = ('PRMSL', 'mean sea level', 'optional')
_LEV_STACK = ['1000_mb', '925_mb', '850_mb', '700_mb', '500_mb',
              '400_mb', '300_mb', '200_mb']

PRODUCTS = {
    'mslp_wind10': dict(label='Sfc MSLP + 10-m wind',
                        var=['UGRD', 'VGRD', 'PRMSL'],
                        lev=['10_m_above_ground', 'mean_sea_level'],
                        idx=[('UGRD', '10 m above ground'), ('VGRD', '10 m above ground'), ('PRMSL', 'mean sea level')]),
    'mslp_pwat':   dict(label='Sfc MSLP + PWAT',
                        var=['PWAT', 'PRMSL'],
                        lev=['entire_atmosphere', 'mean_sea_level'],
                        idx=[('PWAT', 'entire atmosphere'), ('PRMSL', 'mean sea level')]),
    'radar':       dict(label='Simulated radar (comp. dBZ) + MSLP',
                        var=['REFC', 'PRMSL'],
                        lev=['entire_atmosphere', 'mean_sea_level'],
                        idx=[('REFC', 'entire atmosphere'), ('PRMSL', 'mean sea level')]),
    'rh_700_300':  dict(label='700-300 mb mean RH + Z500',
                        var=['RH', 'HGT'],
                        lev=['700_mb', '500_mb', '300_mb'],
                        idx=[('RH', '(700|500|300) mb'), ('HGT', '500 mb'),
                             _SLP_FOR_STAR]),
    'h850_700_wind': dict(label='850/700-mb heights + 850 wind',
                          var=['HGT', 'UGRD', 'VGRD'],
                          lev=['850_mb', '700_mb'],
                        idx=[('HGT', '(850|700) mb'), ('UGRD', '850 mb'), ('VGRD', '850 mb'),
                             _SLP_FOR_STAR]),
    'vort':        dict(label='850-mb vorticity + Z850/Z500 + wind',
                        var=['ABSV', 'HGT', 'UGRD', 'VGRD'],
                        lev=['850_mb', '500_mb'],
                        idx=[('ABSV', '(850|500) mb'), ('HGT', '(850|500) mb'), ('UGRD', '850 mb'), ('VGRD', '850 mb'),
                             _SLP_FOR_STAR]),
    'sim_ir':      dict(label='Simulated IR satellite',
                        var=['SBT124', 'SBT123', 'SBTA1613', 'SBTA1614', 'BRTMP',
                             'REFC', 'TMP', 'RH', 'UGRD', 'VGRD', 'PRMSL'],
                        lev=['top_of_atmosphere', 'entire_atmosphere'] + list(_LEV_STACK)
                            + ['250_mb', '150_mb', '100_mb', 'mean_sea_level'],
                        idx=[('SBT\\w*|BRTMP', '.', 'optional'),
                             ('REFC', 'entire atmosphere'),
                             ('(RH|TMP)', '(1000|925|850|700|500|400|300|250|200|150|100) mb'),
                             ('(UGRD|VGRD)', '(200|300) mb'),
                             ('PRMSL', 'mean sea level')]),
    'thetae_850':  dict(label='850-mb theta-e + MSLP  (thermo)',
                        var=['TMP', 'RH', 'PRMSL'],
                        lev=['850_mb', 'mean_sea_level'],
                        idx=[('TMP', '850 mb'), ('RH', '850 mb'), ('PRMSL', 'mean sea level')]),
    'cape':        dict(label='Surface-based CAPE + MSLP  (thermo)',
                        var=['CAPE', 'PRMSL'],
                        lev=['surface', 'mean_sea_level'],
                        idx=[('CAPE', 'surface'), ('PRMSL', 'mean sea level')]),
    'xsect':       dict(label='Storm-centered W-E cross section',
                        var=['RH', 'TMP', 'UGRD', 'VGRD'],
                        lev=list(_LEV_STACK),
                        idx=[('(RH|TMP|UGRD|VGRD)', '(1000|925|850|700|500|400|300|200) mb'),
                             _SLP_FOR_STAR]),
}


def _raw_bases(model, cycle, sid=None, name=None):
    """Candidate cycle-directory URLs, most likely first. HAFS uses split date/hour
    dirs (proven live this session). HWRF/HMON -- per the layout tropical_wpac's
    a-deck crawler confirmed live -- use a COMBINED hwrf.YYYYMMDDHH dir, usually with
    a per-storm SUBDIR inside (e.g. 'bavi09w/'), so those shapes are probed FIRST;
    the split and date-only shapes are kept as fallbacks."""
    md = MODELS[model]
    if model in ('hfsa', 'hfsb'):
        return [(f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/hafs/prod/"
                 f"{md['tree']}.{cycle:%Y%m%d}/{cycle:%H}/")]
    root = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/{md['tree']}/prod/"
    dirs = [f"{root}{md['tree']}.{cycle:%Y%m%d}/",             # date-only (confirmed live)
            f"{root}{md['tree']}.{cycle:%Y%m%d}/{cycle:%H}/",  # hour-split fallback
            f"{root}{md['tree']}.{cycle:%Y%m%d%H}/"]           # combined fallback
    storm_sub = f"{(name or 'invest').lower()}{sid}/" if sid else None
    bases = []
    for d in dirs:
        if storm_sub:
            bases.append(d + storm_sub)      # GRIBs live in the per-storm subdir
        bases.append(d)                      # ...but probe the bare dir too
    return bases


# ---- legacy-model (HWRF/HMON) directory crawl --------------------------------------------
# HWRF/HMON filenames embed the storm's name AT RUN TIME ('invest09w' -> 'nine09w' ->
# 'bavi09w' as JTWC upgrades it), so guessing the filename from the CURRENT b-deck name
# breaks for any cycle run before the latest rename. Instead: crawl the Apache autoindex
# (same trick tropical_wpac's a-deck finder uses), match on sid + '<tree>prs' + fXXX, and
# descend one level into whatever per-storm subdir actually exists.
_LS_CACHE = {}

def _ls(url):
    """Cached GET of an autoindex page -> list of hrefs, [] if empty page, None if the
    dir does not exist / is unreachable. Cached per process so a 22-frame animation
    costs ~2 listing fetches, not 22."""
    if url in _LS_CACHE:
        return _LS_CACHE[url]
    out, last = None, None
    for _try in range(4):
        # NOMADS's front end has a flaky node behind its load balancer that answers
        # with Location-less 302s (and padded Content-Length values) roughly every
        # other hit -- purely transient, so retry generously before giving up.
        try:
            r = _get(url, timeout=10)
            last = r.status_code
        except Exception as e:
            last = type(e).__name__
            time.sleep(1.0 + 0.5 * _try)
            continue
        if r.status_code == 200 and '<html' in r.text.lower():
            out = re.findall(r'href="([^"?][^"]*)"', r.text)
            break
        if r.status_code in (403, 404):
            break        # definitive: dir isn't there (Akamai says 403 for absent
        time.sleep(1.0 + 0.5 * _try)               # paths), don't retry
    if out is None and last not in (403, 404):
        note = (" -- malformed redirect with no usable Location; transient "
                "front-end fault." if last == 302 else "")
        print(f"[DEBUG] listing GET failed ({last}) <- {url}{note}")
    _LS_CACHE[url] = out
    return out

def _legacy_candidates(model, cycle, sid, tau, name=None, domain='storm'):
    """-> (pairs, verified): (dir_url, filename) pairs for HWRF/HMON pressure-level
    GRIBs at this tau, plus verified=True when the pairs came from a real directory
    listing (i.e. the files provably exist -- no HEAD probe needed) vs. False for
    the name-guess fallback used when every listing was unreachable.
    finest grid first, discovered by crawling -- NOT by guessing the storm name.

    CONFIRMED live via curl 2026-07-04: hwrf/prod holds DATE-ONLY dirs
    (hwrf.YYYYMMDD/), so that shape is probed FIRST; hour-split and combined
    shapes are kept as fallbacks for other NOMADS eras. The crawl descends up to
    two levels, following subdirs that look cycle-relevant (the cycle hour '18/',
    anything containing YYYYMMDDHH) or storm-relevant (containing the sid), since
    the GRIBs may sit under an hour dir, a per-storm dir, or both."""
    md = MODELS[model]
    root = f"https://nomads.ncep.noaa.gov/pub/data/nccf/com/{md['tree']}/prod/"
    dirs = [f"{root}{md['tree']}.{cycle:%Y%m%d}/",             # date-only (live layout)
            f"{root}{md['tree']}.{cycle:%Y%m%d}/{cycle:%H}/",  # hour-split fallback
            f"{root}{md['tree']}.{cycle:%Y%m%d%H}/"]           # combined fallback
    tag, want = f"{md['tree']}prs", f"f{tau:03d}.grb2"
    cyc10, hh = f"{cycle:%Y%m%d%H}", f"{cycle:%H}"
    prefer = {'hwrf': ['.core.', '.storm.', '.synoptic.'],
              'hmon': ['.d3.', '.d2.', '.d1.']}[model]
    if domain == 'parent':
        prefer = prefer[::-1]          # coarse outer grid first
    all_missing = True
    found = []
    for d in dirs:
        links = _ls(d)
        if links is None:
            continue
        all_missing = False
        frontier, seen_dirs = [(d, links)], {d}
        for _depth in range(2):
            nxt = []
            for base, ls_ in frontier:
                for l in ls_:
                    ll = l.lower()
                    if ll.endswith('/'):
                        leaf = ll.rstrip('/').rsplit('/', 1)[-1]
                        if (sid in leaf or leaf == hh or cyc10 in leaf) \
                                and len(seen_dirs) < 9:
                            sd = l if l.startswith('http') else base + l.lstrip('/')
                            if sd not in seen_dirs:
                                seen_dirs.add(sd)
                                nxt.append((sd, _ls(sd) or []))
                    elif (sid in ll and tag in ll and cyc10 in ll
                          and ll.endswith(want)):
                        fn = l.rsplit('/', 1)[-1]
                        bd = base if not l.startswith('http') else l[:l.rfind('/') + 1]
                        found.append((bd, fn))
            frontier = nxt
            if found:
                break
        if found:
            break
    if all_missing:
        print(f"[DEBUG] {md['label']}: no cycle dir for {md['tree']}.{cycle:%Y%m%d} "
              f"on NOMADS (purged by retention, still uploading, or never ran).")
        # last-ditch: the old name-guess pairs, in case only the listings are blocked
        return [(b, fn) for b in _raw_bases(model, cycle, sid, name)
                for fn in md['files'](sid, name, cycle, tau, domain)], False
    def _rank(pair):
        fl = pair[1].lower()
        return next((i for i, g in enumerate(prefer) if g in fl), len(prefer))
    seen, out = set(), []
    for bd, fn in sorted(found, key=_rank):
        if (bd, fn) not in seen:
            seen.add((bd, fn)); out.append((bd, fn))
    if not out:
        print(f"[DEBUG] {md['label']}: cycle {cyc10} dirs exist but hold no "
              f"'{sid}' {tag} f{tau:03d} file for this cycle (model not tasked on "
              f"this storm, or tau not yet uploaded).")
    return out, True


CACHE_DIR = os.path.join(OUTPUT_DIR, 'meso_cache')
_PRUNED = False

def _prune_cache(max_age_h=72):
    """Drop cached subsets older than max_age_h (their cycles are long superseded)."""
    global _PRUNED
    if _PRUNED:
        return
    _PRUNED = True
    try:
        import time as _t
        now = _t.time()
        n = 0
        for fn in os.listdir(CACHE_DIR):
            p = os.path.join(CACHE_DIR, fn)
            if os.path.isfile(p) and now - os.path.getmtime(p) > max_age_h * 3600:
                os.remove(p); n += 1
        if n:
            print(f"[DEBUG] meso cache: pruned {n} stale file(s).")
    except FileNotFoundError:
        pass
    except Exception:
        pass


def _fetch_idx_subset(url, selectors, out_path, timeout=120):
    """Download ONLY the GRIB messages matching (var_regex, level_regex) selectors, using
    the sidecar .idx (byte offsets) + HTTP Range requests -- no grib-filter CGI needed.
    Returns local path or None.

    Hardened:
    * .idx GET and every Range GET retried via a shared keep-alive session, WITHOUT
      retrying permanent statuses (403/404/416) -- hammering those is what provokes
      NOMADS rate-limiting, which then silently kills every later tau.
    * SUBMESSAGE-AWARE: NCEP packs 10-m UGRD+VGRD as submessages of ONE GRIB message,
      so consecutive .idx lines share a byte offset. Naive end = next_start - 1 then
      yields a backwards range (bytes=S..S-1) that can never download -- same-offset
      entries are merged and the range spans to the next DISTINCT offset.
    * Subset REJECTED unless every merged range downloaded and every selector is
      covered; failures are logged with their HTTP status, never silent."""
    r, last = None, None
    for _try in range(4):
        try:
            r = _get(url + '.idx', timeout=30)
            last = r.status_code
            if r.status_code in (200, 403, 404, 416):
                break                     # 200 -> go; others -> permanent, don't hammer
        except Exception as e:
            r, last = None, type(e).__name__
        time.sleep(1.0 + 0.5 * _try)      # rides through the ~every-other-hit 302 flake
    if r is None or r.status_code != 200 or ':' not in r.text[:200]:
        if last not in (403, 404, None):  # 403/404 = file simply absent: stay quiet
            note = (" -- transient front-end flake; retry usually clears it."
                    if last == 302 else "")
            print(f"[DEBUG] idx fetch failed ({last}) <- {url.rsplit('/', 1)[-1]}.idx{note}")
        return None
    lines = [l.split(':') for l in r.text.splitlines() if l.count(':') >= 5]
    starts = [int(l[1]) for l in lines]
    uniq = sorted(set(starts))
    # A selector may be (var_re, lev_re) or (var_re, lev_re, 'optional'). Optional
    # fields (e.g. sim_ir's SBT/BRTMP -- present in HAFS/GFS, absent from HWRF/HMON,
    # where the renderer synthesizes IR from the RH/TMP stack instead) are fetched
    # when present but never fail the completeness gate.
    required = {j for j, s in enumerate(selectors)
                if not (len(s) > 2 and str(s[2]).lower().startswith('opt'))}
    # merge same-offset (submessage) entries: one range per DISTINCT offset
    by_start, order = {}, []
    for i, l in enumerate(lines):
        var, lev = l[3], l[4]
        sels = {j for j, s in enumerate(selectors)
                if re.fullmatch(s[0], var) and re.search(s[1], lev)}
        if sels:
            s = starts[i]
            if s not in by_start:
                by_start[s] = set(); order.append(s)
            by_start[s] |= sels
    if not by_start:
        print(f"[DEBUG] {url.rsplit('/', 1)[-1]} exists but carries none of the requested "
              f"fields (product not derivable from this file).")
        return None
    import bisect
    ranges = []
    for s in order:
        k = bisect.bisect_right(uniq, s)
        end = (uniq[k] - 1) if k < len(uniq) else ''
        ranges.append((s, end, frozenset(by_start[s])))
    os.makedirs(os.path.dirname(out_path) or '.', exist_ok=True)
    path = out_path
    total, got, hit_sel, fails = 0, 0, set(), []
    with open(path, 'wb') as f:
        for s, e, sels in ranges:
            content, last = None, None
            for _try in range(4):
                try:
                    rr = _get(url, timeout=timeout,
                              extra={'Range': f"bytes={s}-{e}"})
                    last = rr.status_code
                    if rr.status_code in (200, 206) and rr.content[:4] == b'GRIB':
                        content = rr.content
                        break
                    if rr.status_code in (403, 404, 416):
                        break             # permanent: retrying just angers NOMADS
                except Exception as ex:
                    last = type(ex).__name__
                time.sleep(1.5)
            if content is None:
                fails.append(f"bytes={s}-{e} -> {last}")
                continue
            f.write(content); total += len(content); got += 1
            hit_sel.update(sels)
            time.sleep(0.2)               # courtesy gap between range hits
    missing = required - hit_sel
    if got < len(ranges) or missing or total < 4000:
        # Partial subset -> discard so the caller falls through (next grid / filter CGI /
        # honest "no data") instead of rendering a frame from half the fields.
        try:
            os.remove(path)
        except Exception:
            pass
        miss_txt = ", ".join(f"{selectors[j][0]}@{selectors[j][1]}" for j in sorted(missing))
        print(f"[DEBUG] idx-subset INCOMPLETE ({got}/{len(ranges)} msgs"
              + (f"; unmet: {miss_txt}" if missing else "")
              + (f"; failed: {'; '.join(fails)}" if fails else "")
              + (f"; only {total} B" if not missing and got == len(ranges) else "")
              + f") <- {url.rsplit('/', 1)[-1]} -- discarded, will retry/fallback.")
        return None
    print(f"[DEBUG] idx-subset: {got} message(s), {total/1e6:.1f} MB <- {url.rsplit('/',1)[-1]}")
    return path


def fetch_field(storm_id, model, product, cycle, tau, box, domain='storm'):
    """Subsetted GRIB2 for one product/tau. PRIMARY: .idx byte-range subsetting of the
    raw NOMADS file (always available when the file is). FALLBACK: the grib-filter CGI
    (not served for every dataset -- the HAFS filter 404s, which is why the filter-only
    version came back empty while the cycle probe saw the raw files fine)."""
    md = MODELS[model]
    pd_ = PRODUCTS[product]
    sid = _storm_sid(storm_id)
    _, _, name = _first_guess(storm_id) if model in ('hwrf', 'hmon') else (None, None, None)
    _prune_cache()
    _dtag = '_parent' if domain == 'parent' else ''
    cache_path = os.path.join(
        CACHE_DIR, f"{storm_id}_{model}_{cycle:%Y%m%d%H}_{product}{_dtag}_f{tau:03d}.grb2")
    # The real-BT '.sat.' subset caches under its OWN name, checked FIRST: the old
    # single cache meant a synthesis subset cached on an earlier run permanently
    # short-circuited the sat probe (seen live: 'F030 <- CACHE, no download' before
    # the sat file was ever tried). A failed sat probe still falls back to the
    # synthesis cache below, so the extra probe costs one .idx GET per new frame.
    _want_sat = product == 'sim_ir'   # every model gets ONE cheap sat probe
    sat_cache = cache_path[:-len('.grb2')] + '_sat.grb2'
    if _want_sat and os.path.isfile(sat_cache + '.rejected'):
        _want_sat = False              # this sat file already proved unusable
    if _want_sat and os.path.isfile(sat_cache) and os.path.getsize(sat_cache) > 4000:
        print(f"[DEBUG] {md['label']} sim_ir F{tau:03d} <- CACHE (REAL simulated BT, "
              f"{os.path.getsize(sat_cache)/1e6:.1f} MB, no download)")
        return sat_cache
    if not _want_sat and os.path.isfile(cache_path) and os.path.getsize(cache_path) > 4000:
        print(f"[DEBUG] {md['label']} {product} F{tau:03d} <- CACHE "
              f"({os.path.getsize(cache_path)/1e6:.1f} MB, no download)")
        return cache_path
    if model in ('hwrf', 'hmon'):
        cands, _ = _legacy_candidates(model, cycle, sid, tau, name, domain)
    else:
        cands = [(b, fn) for b in _raw_bases(model, cycle, sid, name)
                 for fn in md['files'](sid, name, cycle, tau, domain)]
    if _want_sat:
        # HAFS ships the model's REAL simulated brightness temps (its own radiative
        # transfer -- warm core, canopy and outflow handled by the model, not by any
        # RH heuristic) in a companion '.sat.' GRIB next to '.atm.'. The sat files
        # PROVED live (probe log: 'exists but carries none of the requested fields')
        # -- the name selector was the failure: NCO's wgrib2 has no mnemonic for
        # these NCEP-local params, so the .idx names them
        # 'var discipline=3 center=7 local_table=1 parmcat=192 parm=NN', which
        # 'SBT\\w*' can never match. The sat file contains ONLY BT channels, so
        # match by LEVEL instead of name (top-of-atmosphere first, then anything),
        # and let _pick_bt rank the decoded channels. PRMSL comes from the atm
        # file (GRIB messages are self-contained; byte concat is a valid file).
        for base, fn in cands:
            # HAFS: '.atm.' -> '.sat.'; legacy HWRF/HMON published their simulated
            # GOES products under a 'sat' tree token -- probe it the same way (a
            # miss is one quiet .idx GET and falls straight back to the synthesis).
            sfn = fn.replace('.atm.', '.sat.') \
                    .replace('hwrfprs', 'hwrfsat').replace('hmonprs', 'hmonsat')
            if sfn == fn:
                continue
            bt_part = _fetch_idx_subset(base + sfn,
                                        [('.*', '(top of atmos|nominal top)')],
                                        sat_cache + '.sat.tmp') \
                or _fetch_idx_subset(base + sfn, [('.*', '.')],
                                     sat_cache + '.sat.tmp')
            if not bt_part:
                continue
            sl_part = _fetch_idx_subset(base + fn, [('PRMSL', 'mean sea level')],
                                        sat_cache + '.slp.tmp')
            with open(sat_cache, 'wb') as _o:
                for _p in (bt_part, sl_part):
                    if _p:
                        with open(_p, 'rb') as _i:
                            _o.write(_i.read())
                        try:
                            os.remove(_p)
                        except Exception:
                            pass
            print(f"[DEBUG] {md['label']} sim_ir F{tau:03d} <- REAL simulated BT "
                  f"({sfn}) + PRMSL from atm")
            return sat_cache
        # sat probe missed: reuse an existing synthesis subset before re-downloading
        if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 4000:
            print(f"[DEBUG] {md['label']} {product} F{tau:03d} <- CACHE "
                  f"({os.path.getsize(cache_path)/1e6:.1f} MB, no download)")
            return cache_path
    for base, fn in cands:
        path = _fetch_idx_subset(base + fn, pd_['idx'], cache_path)
        if path:
            print(f"[DEBUG] {md['label']} {product} F{tau:03d} <- {cycle:%Y%m%d%H} (idx-ranged)")
            return path
    lon0, lon1, lat0, lat1 = box
    _prod_root = 'https://nomads.ncep.noaa.gov/pub/data/nccf/com/'
    filt_cands = []
    for base, fn in cands:
        # grib-filter 'dir' is the path below the model's prod tree, e.g.
        # '/hwrf.2026070406/nine09w' -- derive it from the REAL dir we crawled.
        tail = base.split('/prod/', 1)[-1] if '/prod/' in base else ''
        dirp = '/' + tail.strip('/') if tail else f"/{md['tree']}.{cycle:%Y%m%d%H}"
        if (dirp, fn) not in filt_cands:
            filt_cands.append((dirp, fn))
    for dirp, fn in filt_cands:
        params = {'file': fn, 'dir': dirp, 'subregion': '',
                  'leftlon': f"{lon0:.2f}", 'rightlon': f"{lon1:.2f}",
                  'bottomlat': f"{lat0:.2f}", 'toplat': f"{lat1:.2f}"}
        for v in pd_['var']:
            params[f'var_{v}'] = 'on'
        for l in pd_['lev']:
            params[f'lev_{l}'] = 'on'
        try:
            r = _get(f"https://nomads.ncep.noaa.gov/cgi-bin/{md['filt']}",
                     timeout=120, params=params)
        except Exception:
            continue
        if r.status_code == 200 and len(r.content) > 4000 and r.content[:4] == b'GRIB':
            os.makedirs(CACHE_DIR, exist_ok=True)
            path = cache_path
            with open(path, 'wb') as f:
                f.write(r.content)
            print(f"[DEBUG] {md['label']} {product} F{tau:03d} <- {cycle:%Y%m%d%H} "
                  f"({len(r.content)/1e6:.1f} MB)")
            return path
    print(f"[DEBUG] {md['label']} F{tau:03d}: no data on NOMADS "
          f"(cycle {cycle:%Y%m%d%H}; model may not be tasked on {storm_id}).")
    return None


def _open_grib_eccodes(path):
    """Per-MESSAGE decode via eccodes (the library cfgrib is built on). cfgrib's
    dataset builder xr.merge()s variables that share a name, which fused all the
    identically-named 'unknown' sat channels into ONE hybrid field -- here every
    message lands in its own dict entry. Legacy HWRF sat messages additionally
    use local level types and grid metadata that strict key lookups choke on
    (KeyValueNotFoundError on all 17 channels, seen live), so every metadata key
    is optional with fallbacks: geolocation via codes_grib_get_data when the
    latitudes array is unavailable, grid shape inferred from scan-row breaks
    when Ni/Nj are absent, and GRIB fill masked even without a bitmap."""
    import eccodes as ec
    out = {}
    _ok, _fail, _last_err = 0, 0, ''

    def _g(gid, key, default=None):
        try:
            return ec.codes_get(gid, key)
        except Exception:
            return default

    with open(path, 'rb') as f:
        while True:
            gid = ec.codes_grib_new_from_file(f)
            if gid is None:
                break
            try:
                sn = str(_g(gid, 'shortName', 'unknown') or 'unknown')
                tol = str(_g(gid, 'typeOfLevel', 'unknown') or 'unknown')
                try:
                    lev = int(_g(gid, 'level', 0) or 0)
                except Exception:
                    lev = 0
                vals = np.asarray(ec.codes_get_values(gid), dtype=float).ravel()
                mv = _g(gid, 'missingValue', None)
                if mv is not None:
                    vals = np.where(vals == float(mv), np.nan, vals)
                vals = np.where(np.abs(vals) >= 9e20, np.nan, vals)  # bitmap-less fill
                try:
                    la = np.asarray(ec.codes_get_array(gid, 'latitudes'),
                                    dtype=float).ravel()
                    lo = np.asarray(ec.codes_get_array(gid, 'longitudes'),
                                    dtype=float).ravel()
                except Exception:
                    _d = ec.codes_grib_get_data(gid)   # works for any known grid
                    la = np.asarray([_p.lat for _p in _d], dtype=float)
                    lo = np.asarray([_p.lon for _p in _d], dtype=float)
                    vals = np.asarray([_p.value for _p in _d], dtype=float)
                    if mv is not None:
                        vals = np.where(vals == float(mv), np.nan, vals)
                    vals = np.where(np.abs(vals) >= 9e20, np.nan, vals)
                nj, ni = _g(gid, 'Nj'), _g(gid, 'Ni')
                if not nj or not ni or int(nj) * int(ni) != vals.size:
                    nj = _g(gid, 'Ny') or _g(gid, 'numberOfPointsAlongAMeridian')
                    ni = _g(gid, 'Nx') or _g(gid, 'numberOfPointsAlongAParallel')
                if not nj or not ni or int(nj) * int(ni) != vals.size:
                    _brk = np.where(np.diff(lo) < -1.0)[0]   # scan-row wraparounds
                    _ni = int(_brk[0] + 1) if _brk.size else vals.size
                    if _ni > 1 and vals.size % _ni == 0:
                        nj, ni = vals.size // _ni, _ni
                    else:
                        raise ValueError('cannot infer 2-D grid shape')
                nj, ni = int(nj), int(ni)
                la, lo, vals = (a.reshape(nj, ni) for a in (la, lo, vals))
                key = (sn, tol, lev)
                if key in out:
                    try:
                        pn = int(_g(gid, 'parameterNumber', len(out)))
                    except Exception:
                        pn = len(out)
                    key = (f"{sn}#{pn}", tol, lev)
                    while key in out:
                        key = (key[0] + "x", key[1], key[2])
                out[key] = (la, lo, vals)
                _ok += 1
            except Exception as _me:
                _fail += 1
                _last_err = f"{type(_me).__name__}: {_me}"
            finally:
                try:
                    ec.codes_release(gid)
                except Exception:
                    pass
    if _fail:
        print(f"[DEBUG] eccodes decode: {_ok} message(s) ok, {_fail} FAILED "
              f"(last error: {_last_err[:160]})")
    return out


def _open_grib(path):
    """dict of {(shortName, typeOfLevel, level): (lats, lons, values)} via
    eccodes (per-message, channel-safe) with pygrib/cfgrib fallbacks."""
    out = {}
    try:
        out = _open_grib_eccodes(path)
        if out:
            return out
    except Exception as _e_ec:
        print(f"[DEBUG] eccodes per-message decode unavailable ({_e_ec}); "
              "falling back to pygrib/cfgrib.")
    try:
        import pygrib
        g = pygrib.open(path)
        for msg in g:
            try:
                la, lo = msg.latlons()
                # The HAFS '.sat.' channels all decode as shortName 'unknown' at
                # nominalTop level 0 -- a single dict key would keep only the LAST
                # channel. Suffix colliding keys with the GRIB parameterNumber so
                # every channel survives for _pick_bt to rank.
                _key = (msg.shortName, msg.typeOfLevel, int(getattr(msg, 'level', 0)))
                if _key in out:
                    _pn = getattr(msg, 'parameterNumber', len(out))
                    _key = (f"{msg.shortName}#{_pn}", msg.typeOfLevel,
                            int(getattr(msg, 'level', 0)))
                    while _key in out:
                        _key = (_key[0] + "x", _key[1], _key[2])
                out[_key] = (la, lo, np.asarray(msg.values, dtype=float))
            except Exception:
                continue
        if out:
            return out
    except Exception as e1:
        _e1 = e1
    try:
        import xarray as xr
        import cfgrib
        for ds in cfgrib.open_datasets(path):
            tol = ds.attrs.get('GRIB_typeOfLevel', '') or \
                  next((ds[v].attrs.get('GRIB_typeOfLevel', '') for v in ds.data_vars), '')
            la, lo = ds['latitude'].values, ds['longitude'].values
            if la.ndim == 1:
                lo, la = np.meshgrid(lo, la)
            levs = np.atleast_1d(ds[ds[list(ds.data_vars)[0]].dims[0]].values) \
                if ds[list(ds.data_vars)[0]].ndim == 3 else [0]
            for v in ds.data_vars:
                arr = ds[v].values
                if arr.ndim == 2:
                    # SINGLE-LEVEL fields have no level DIMENSION -- the level rides as a
                    # scalar coordinate (e.g. isobaricInhPa=850). Registering these as
                    # level 0 (the old behavior) made every single-level isobaric fetch
                    # (TMP@850, RH@850, U/V@850) invisible to _pick -- the theta-e bug.
                    _lv = 0
                    try:
                        if tol and tol in ds[v].coords:
                            _lv = int(float(ds[v].coords[tol].values))
                        else:
                            for _cn in ds[v].coords:
                                _cv = ds[v].coords[_cn]
                                if getattr(_cv, 'ndim', 1) == 0 and _cn not in (
                                        'latitude', 'longitude', 'time', 'step',
                                        'valid_time', 'number'):
                                    _f = float(_cv.values)
                                    if np.isfinite(_f) and 0 < _f < 100000:
                                        _lv = int(_f)
                                        break
                    except Exception:
                        pass
                    # The '.sat.' channels ALL decode as data_var 'unknown' in
                    # separate cfgrib datasets -- one dict key kept only the LAST
                    # channel (which for HAFS was a simulated MICROWAVE channel:
                    # 76 K scattering minima, radiometrically-cold ocean -- the
                    # 'inverted' -197 C frame). Suffix colliding keys with the
                    # GRIB parameterNumber so every channel survives for ranking.
                    _key = (v, tol, _lv)
                    if _key in out:
                        _pn = ds[v].attrs.get('GRIB_parameterNumber',
                                              ds[v].attrs.get('GRIB_paramId', len(out)))
                        _key = (f"{v}#{_pn}", tol, _lv)
                        while _key in out:
                            _key = (_key[0] + "x", _key[1], _key[2])
                    out[_key] = (la, lo, arr)
                else:
                    for k, lv in enumerate(levs):
                        out[(v, tol, int(lv))] = (la, lo, arr[k])
        return out
    except Exception as e2:
        raise RuntimeError(f"GRIB decode failed ({_e1 if '_e1' in dir() else ''}; {e2}). "
                           "pip install pygrib   or   pip install cfgrib eccodes")


def _pick(fields, names, tol=None, lev=None):
    for (sn, t, l), v in fields.items():
        if sn in names and (tol is None or tol in t) and (lev is None or l == lev):
            return v
    return None


def _pick_bt(fields, sat_file=False):
    """Find the model's REAL simulated brightness temperature no matter how the GRIB
    tables spell it -- including the '.sat.' channels NCO's wgrib2 cannot name, which
    decode as shortName 'unknown' at nominalTop. Collect EVERY Kelvin-plausible
    candidate and rank: (a) an explicit window-channel name (SBTA1613 / SBT124-style)
    wins outright; (b) otherwise prefer the channel whose warm end is warmest --
    IR-window channels see the ~300 K sea surface, water-vapor channels top out near
    250-260 K, so max p99 reliably lands on a 10-12 um window channel.
    Returns (lats, lons, K) or None."""
    _not_bt = {'t', 'tmp', 'r', 'rh', 'prmsl', 'msl', 'u', 'v', 'ugrd', 'vgrd'}
    best, best_score, _seen, _rej = None, -1e9, [], []
    for (sn, tol, _lev), (la, lo, arr) in fields.items():
        s, t = str(sn).lower(), str(tol).lower().replace('_', '').replace(' ', '')
        namey = s.startswith('sbt') or 'bright' in s or s.split('#')[0] in ('bt', 'btmp', 'brtmp')
        topy = ('nominaltop' in t) or ('topofatmosphere' in t)
        # sat_file=True: the fields came from a dedicated '.sat.'/'hwrfsat' subset,
        # which contains ONLY brightness-temperature channels (+ the PRMSL we
        # appended, excluded below by name and by the Kelvin gate). HWRF's sat
        # messages decode with level types that are neither nominalTop nor
        # top-of-atmosphere, so the name/level gate rejected all 17 channels and
        # the frame died -- for a known sat file the Kelvin gate + ranking IS the
        # filter, no naming assumptions needed.
        if sat_file:
            if s.split('#')[0] in _not_bt:
                continue
        elif not (namey or (topy and s.split('#')[0] not in _not_bt)):
            continue
        v = np.asarray(arr, dtype=float)
        good = v[np.isfinite(v)]
        if good.size == 0:
            _rej.append(f"{sn}[all-missing]")          # e.g. a sensor that cannot
            continue                                   # see this basin
        _med = float(np.nanmedian(good))
        if not (120.0 < _med < 340.0):
            _rej.append(f"{sn}[median {_med:.0f}, not K]")
            continue                                   # not Kelvin -> not a BT field
        windowy = any(k in s for k in ('1613', '1713', '123', '124', 'b13', 'ch13'))
        p1, p99 = (float(np.nanpercentile(good, 1)), float(np.nanpercentile(good, 99)))
        score = (2000.0 if windowy else (500.0 if namey else 0.0)) + p99
        # MICROWAVE GUARD: simulated MW channels share the Kelvin range but their
        # COLD end betrays them -- ice scattering drives eyewall BT below 150 K
        # (76 K seen live), which no IR channel can reach (coldest anvils ~180 K).
        if p1 < 160.0:
            score -= 800.0
        _seen.append(f"{sn}[{p1 - 273.15:.0f}..{p99 - 273.15:.0f}C]")
        if score > best_score:
            best, best_score = (la, lo, v, p1, p99), score
    if best is not None and sat_file and best[3] < 160.0:
        print(f"[DEBUG] _pick_bt: best available channel is MICROWAVE-like "
              f"(p1 {best[3] - 273.15:.0f} C) -- no usable IR in this sat file.")
        best = None
    if best is None:
        if _seen or _rej:
            print("[DEBUG] _pick_bt: NO usable channel. roster: "
                  + "  ".join(_seen + _rej))
        return None
    la, lo, v, p1, p99 = best
    print(f"[DEBUG] _pick_bt: selected channel spans {p1 - 273.15:.0f}.."
          f"{p99 - 273.15:.0f} C (p1..p99); candidates: " + "  ".join(_seen))
    return la, lo, v


def _smooth2(a, passes=2):
    """Tiny 3x3 box blur (pure numpy, NaN-safe) so the SYNTHESIZED cloud-top field
    loses its salt-and-pepper RH noise and reads like a continuous satellite scene."""
    a = np.asarray(a, dtype=float)
    for _ in range(passes):
        p = np.pad(a, 1, mode='edge')
        w = np.isfinite(p).astype(float)
        p = np.where(np.isfinite(p), p, 0.0)
        num = sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3))
        den = sum(w[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3))
        a = np.where(den > 0, num / np.maximum(den, 1e-9), a)
    return a


def _cirrus_blowoff(bt, u, v, dx_m, dy_m, total_s=1500.0, decay_total=6.0):
    """Streak the cold canopy DOWNWIND of the outflow-level flow, like real anvil
    blowoff. Semi-Lagrangian with SUB-PIXEL steps: min-compositing snapshots more
    than ~1 px apart stamps hard-edged ghost copies of every feature along the
    flow (the 'painting' artifact), so dt is chosen from the fastest wind on the
    grid to keep each resampling jump under 0.9 px. decay warms the plume with
    distance so streaks fade. NaN-SAFE: missing u/v pixels advect nothing."""
    bt = np.asarray(bt, dtype=float)
    ny, nx = bt.shape
    u = np.nan_to_num(np.asarray(u, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    v = np.nan_to_num(np.asarray(v, dtype=float), nan=0.0, posinf=0.0, neginf=0.0)
    adx, ady = np.maximum(np.abs(dx_m), 1.0), np.maximum(np.abs(dy_m), 1.0)
    px_per_s = float(max(np.max(np.abs(u) / adx), np.max(np.abs(v) / ady), 1e-9))
    steps = int(np.clip(np.ceil(total_s * px_per_s / 0.9), 2, 40))
    dt = total_s / steps
    decay = decay_total / steps
    jj, ii = np.meshgrid(np.arange(ny, dtype=float), np.arange(nx, dtype=float),
                         indexing='ij')
    sj = np.clip(np.nan_to_num(jj - v * dt / dy_m, nan=0.0), 0, ny - 1)
    si = np.clip(np.nan_to_num(ii - u * dt / dx_m, nan=0.0), 0, nx - 1)
    j0 = np.floor(sj).astype(int); i0 = np.floor(si).astype(int)
    j1 = np.minimum(j0 + 1, ny - 1); i1 = np.minimum(i0 + 1, nx - 1)
    fj, fi = sj - j0, si - i0
    out, cur = bt.copy(), bt.copy()
    for _ in range(steps):
        cur = (cur[j0, i0] * (1 - fj) * (1 - fi) + cur[j1, i0] * fj * (1 - fi)
               + cur[j0, i1] * (1 - fj) * fi + cur[j1, i1] * fj * fi) + decay
        out = np.fmin(out, cur)        # fmin: a NaN operand never wins
    return out


# ---- rendering ---------------------------------------------------------------------------
def _goes_ir_cmap():
    """The exact GOES Ch-14 IR enhancement from sat.py (white -> black -> red -> orange ->
    green -> blue -> purple cold tops, gray warm scene), so the SYNTHESIZED satellite
    reads identically to the real one. Returns (cmap, norm, ticks)."""
    node_levels = np.array([-110, -75, -65, -55, -45, -28, -20, -15, 25.999, 26, 56])
    node_colors = [(1, 1, 1), (0, 0, 0), (1, 0, 0), (1, 0.5, 0), (0, 1, 0),
                   (0, 0, 1), (0.5, 0, 0.5), (1, 1, 1), (0, 0, 0), (0.7, 0.7, 0.7), (0, 0, 0)]
    span = node_levels.max() - node_levels.min()
    nodes = (node_levels - node_levels.min()) / span
    nodes[0], nodes[-1] = 0.0, 1.0
    cmap = mcolors.LinearSegmentedColormap.from_list('custom_ir_cmap',
                                                     list(zip(nodes, node_colors)))
    norm = mcolors.Normalize(vmin=-110, vmax=56)
    return cmap, norm, [-110, -75, -65, -55, -45, -28, -15, 26, 56]


# Wind has no ceiling: the top bin (>=137 kt, Saffir-Simpson Cat 5) is the
# colorbar's POINTED end, filled with its own over color, like the NEXRAD bar.
_WKT_BREAKS = [0, 20, 34, 50, 64, 83, 96, 113, 137]
_WKT_COLORS = ['#3B4A5A', '#5C7A99', '#00FA9A', '#7FE07F', '#FFD700',
               '#FFA500', '#FF4500', '#DA70D6']
_WKT_OVER = '#FF00FF'


def _wkt_cmap():
    cm = mcolors.ListedColormap(_WKT_COLORS)
    cm.set_over(_WKT_OVER)
    return cm, mcolors.BoundaryNorm(_WKT_BREAKS, len(_WKT_COLORS))


def _open_top(name, over):
    """A continuous ramp whose values run on past vmax: pointed end, own color."""
    cm = plt.get_cmap(name).copy()
    cm.set_over(over)
    return cm


# The second height field (700 mb beside 850, Z500 beside Z850). It was the
# glass cyan -- the coastline and border color -- so it read as geography.
# Black holds on the slate calm-wind fill and every wind color; vorticity's
# inferno ramp is black at its low end, so Z500 there goes lime instead.
_H_UPPER = '#000000'
_H_UPPER_ON_INFERNO = '#7CFC00'
_DBZ_BREAKS = list(range(5, 76, 5))
# Classic NWS reflectivity ladder, one color per 5-dBZ bin (5..75): brightness climbs
# MONOTONICALLY with intensity. 'turbo' does not -- both of its ends are near-black,
# so 65-75 dBZ eyewall pixels rendered DARKER than 40-dBZ rainbands on the dark theme
# (the "inverted" look), and 5-10 dBZ drizzle sat near-invisible dark purple.
_DBZ_COLORS = ['#04E9E7', '#019FF4', '#0300F4', '#02FD02', '#01C501',
               '#008E00', '#FDF802', '#E5BC00', '#FD9500', '#FD0000',
               '#D40000', '#BC0000', '#F800FD', '#9854C6']   # >75 dBZ -> white (set_over)

def _theta_e(tK, rh, p_hpa):
    es = 6.112 * np.exp(17.67 * (tK - 273.15) / (tK - 29.65))
    e = np.clip(rh, 1, 100) / 100.0 * es
    r = 0.622 * e / np.maximum(p_hpa - e, 1.0)
    tl = 2840.0 / (3.5 * np.log(tK) - np.log(np.maximum(e, 0.01)) - 4.805) + 55.0
    return tK * (1000.0 / p_hpa) ** (0.2854 * (1 - 0.28 * r)) * \
        np.exp(r * (1 + 0.81 * r) * (3376.0 / tl - 2.54))

def _slp_contours(ax, fields):
    sl = _pick(fields, ('prmsl', 'msl', 'PRMSL'), 'meanSea')
    if sl is None:
        return None
    la, lo, v = sl
    cs = ax.contour(lo, la, v / 100.0, levels=np.arange(850, 1032, 4), colors='white',
                    linewidths=0.9, alpha=0.9, transform=ccrs.PlateCarree(), zorder=2.6)
    try:
        for t in ax.clabel(cs, fmt='%d', fontsize=7.5, colors='white') or []:
            t.set_path_effects(TEXT_OUTLINE)
    except Exception:
        fb_softfail.note_cosmetic_current('contour labels (slp contours)')
    return sl

def _crop_fields(fields, box, pad=2.0):
    """Slice every field to the view box (+pad deg). The parent/synoptic grids span
    tens of degrees around the nest; cropping BEFORE rendering (a) keeps the barb
    thinning (grid-index based) tied to the view instead of the whole domain,
    (b) stops _center_from locking onto some OTHER low at the far edge of the
    parent domain, and (c) cuts pcolormesh work by ~10x. Any field that cannot be
    cropped cleanly passes through untouched."""
    w, e, s, n = box
    out = {}
    for k, (la, lo, v) in fields.items():
        try:
            inb = ((lo >= w - pad) & (lo <= e + pad) &
                   (la >= s - pad) & (la <= n + pad))
            jj, ii = np.where(inb)
            if jj.size < 4:
                out[k] = (la, lo, v); continue
            j0, j1 = int(jj.min()), int(jj.max()) + 1
            i0, i1 = int(ii.min()), int(ii.max()) + 1
            out[k] = (la[j0:j1, i0:i1], lo[j0:j1, i0:i1], v[j0:j1, i0:i1])
        except Exception:
            out[k] = (la, lo, v)
    return out


def _center_from(fields):
    """(lat, lon, min SLP hPa or nan, legend wording) of the MODEL's storm.
    The surface low when the frame carries PRMSL; otherwise the lowest 850-mb
    (then 700, 500) height -- a subset cached before every product fetched PRMSL
    has none, and the old box-middle fallback parked the star on the current fix,
    degrees from the model's vortex."""
    sl = _pick(fields, ('prmsl', 'msl', 'PRMSL'), 'meanSea')
    if sl is not None and np.isfinite(sl[2]).any():
        la, lo, v = sl
        j, i = np.unravel_index(np.nanargmin(v), v.shape)
        return (float(la[j, i]), float(lo[j, i]), float(np.nanmin(v) / 100.0),
                'Model storm center (min SLP)')
    for lev in (850, 700, 500):
        h = _pick(fields, ('gh', 'hgt', 'HGT'), 'isobaricInhPa', lev)
        if h is not None and np.isfinite(h[2]).any():
            la, lo, v = h
            j, i = np.unravel_index(np.nanargmin(v), v.shape)
            return (float(la[j, i]), float(lo[j, i]), float('nan'),
                    f'Model storm center (min {lev}-mb height)')
    any_f = next(iter(fields.values()))
    la, lo, _ = any_f
    return (float(np.nanmean(la)), float(np.nanmean(lo)), float('nan'),
            'Map center (no model low found)')


def render_frame(storm_id, model, product, cycle, tau, half_deg=5.0,
                 output_dir=OUTPUT_DIR, save_to=None, domain='storm'):
    fx_lat, fx_lon, name = _first_guess(storm_id)
    if fx_lat is None:
        print("[DEBUG] No current fix; RAL probes unreachable."); return None
    if domain == 'parent' and half_deg == 5.0:
        half_deg = 17.5                # ~35-deg-wide synoptic window (TT-parent style)
    grow = 0.0 if domain == 'parent' else 2.5 + 0.06 * tau
    box = (fx_lon - half_deg - grow, fx_lon + half_deg + grow,
           fx_lat - half_deg - grow, fx_lat + half_deg + grow)
    path = fetch_field(storm_id, model, product, cycle, tau, box, domain)
    if path is None:
        return None
    fields = _open_grib(path)   # cached on disk (output/meso_cache) for instant re-renders
    if not fields:
        print("[DEBUG] Subset decoded empty."); return None
    if domain == 'parent':
        fields = _crop_fields(fields, box)

    c_lat, c_lon, c_slp, c_what = _center_from(fields)
    md, pd_ = MODELS[model], PRODUCTS[product]
    valid = cycle + timedelta(hours=tau)

    if product == 'xsect':
        return _render_xsect(fields, storm_id, name, md, pd_, cycle, tau, valid,
                             c_lat, c_lon, half_deg, output_dir, save_to)

    fig = plt.figure(figsize=(11.5, 11.5), facecolor='#262626')
    # The slim header is a third the height of the plate; the map takes the
    # rest -- but it is SQUARE, so a taller map is a wider one, and past 0.875
    # it pushes the colorbar's label off the right edge.
    ax = fig.add_axes([0.045, 0.045, 0.875, 0.875] if _lite()
                      else [0.055, 0.045, 0.875, 0.855],
                      projection=ccrs.PlateCarree())
    ax.set_extent([c_lon - half_deg, c_lon + half_deg,
                   c_lat - half_deg, c_lat + half_deg], crs=ccrs.PlateCarree())
    ax.set_facecolor('#0E151D')
    pm, cb_label, cb_ticks, cb_extend = None, '', None, 'neither'
    stat_txt = None            # per-product headline number, bottom-left corner
    leg_items = []             # (kind, color, label) -> bottom-right symbology legend

    if product == 'mslp_wind10':
        f = _pick(fields, ('10u', 'u10', 'u'), 'heightAboveGround')
        g = _pick(fields, ('10v', 'v10', 'v'), 'heightAboveGround')
        if f and g:
            la, lo, u = f; _, _, v = g
            pm = ax.pcolormesh(lo, la, np.hypot(u, v) * 1.94384,
                               cmap=_wkt_cmap()[0], norm=_wkt_cmap()[1],
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label, cb_ticks, cb_extend = '10-m wind (kt)', _WKT_BREAKS[1:], 'max'
            stat_txt = f"max sustained wind: {np.nanmax(np.hypot(u, v)) * 1.94384:.0f} kt"
            # SPARSE barbs so the field reads without clutter: ~15 barbs across the box,
            # white with a thin black stroke so they hold on any fill color.
            s = max(1, min(la.shape) // 15)
            ax.barbs(lo[::s, ::s], la[::s, ::s],
                     u[::s, ::s] * 1.94384, v[::s, ::s] * 1.94384,
                     length=5.5, color='white', linewidth=0.7, alpha=0.95,
                     path_effects=[pe.withStroke(linewidth=1.8, foreground='black')],
                     transform=ccrs.PlateCarree(), zorder=3.1)
            leg_items.append(('barb', 'white', '10-m wind barbs (kt)'))
        if _slp_contours(ax, fields):
            leg_items.append(('line', 'white', 'MSLP isobars (4 hPa)'))
    elif product == 'mslp_pwat':
        f = _pick(fields, ('pwat', 'tcwv', 'PWAT'))
        if f:
            la, lo, w = f
            pm = ax.pcolormesh(lo, la, w, cmap=_open_top('turbo', '#FF00FF'), vmin=20, vmax=80,
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label = 'Precipitable water (mm)'; cb_extend = 'max'
            stat_txt = f"max PWAT: {np.nanmax(w):.0f} mm"
        if _slp_contours(ax, fields):
            leg_items.append(('line', 'white', 'MSLP isobars (4 hPa)'))
    elif product == 'radar':
        f = _pick(fields, ('refc', 'REFC'))
        if f:
            la, lo, z = f
            _dbz_cmap = mcolors.ListedColormap(_DBZ_COLORS)
            _dbz_cmap.set_over('#FDFDFD')          # BoundaryNorm sends >=75 dBZ here
            pm = ax.pcolormesh(lo, la, np.ma.masked_less(z, 5), cmap=_dbz_cmap,
                               norm=mcolors.BoundaryNorm(_DBZ_BREAKS, len(_DBZ_COLORS)),
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label, cb_ticks = 'Composite reflectivity (dBZ)', _DBZ_BREAKS[::2]
            cb_extend = 'max'
            stat_txt = f"max reflectivity: {np.nanmax(z):.0f} dBZ"
        if _slp_contours(ax, fields):
            leg_items.append(('line', 'white', 'MSLP isobars (4 hPa)'))
    elif product == 'rh_700_300':
        rhs = [ _pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', l) for l in (700, 500, 300) ]
        rhs = [x for x in rhs if x]
        if rhs:
            la, lo, _ = rhs[0]
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', category=RuntimeWarning)
                _mean_rh = np.nanmean([x[2] for x in rhs], axis=0)
            pm = ax.pcolormesh(lo, la, _mean_rh,
                               cmap='BrBG', vmin=0, vmax=100, shading='auto',
                               transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label = '700-300 mb mean RH (%)'
            stat_txt = (f"layer-mean RH: {np.nanmean(_mean_rh):.0f}%  \u00b7  "
                        f"driest {np.nanmin(_mean_rh):.0f}%")
        h5 = _pick(fields, ('gh', 'hgt', 'HGT'), 'isobaricInhPa', 500)
        if h5:
            la, lo, h = h5
            leg_items.append(('line', 'white', '500-mb heights (dam)'))
            cs = ax.contour(lo, la, h / 10.0, levels=np.arange(480, 600, 3),
                            colors='white', linewidths=0.9, transform=ccrs.PlateCarree(), zorder=2.6)
            try:
                ax.clabel(cs, fmt='%d', fontsize=7.5, colors='white')
            except Exception:
                fb_softfail.note_cosmetic_current('contour labels (frame)')
    elif product == 'h850_700_wind':
        f = _pick(fields, ('u',), 'isobaricInhPa', 850)
        g = _pick(fields, ('v',), 'isobaricInhPa', 850)
        if f and g:
            la, lo, u = f; _, _, v = g
            pm = ax.pcolormesh(lo, la, np.hypot(u, v) * 1.94384,
                               cmap=_wkt_cmap()[0], norm=_wkt_cmap()[1],
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label, cb_ticks, cb_extend = '850-mb wind (kt)', _WKT_BREAKS[1:], 'max'
            stat_txt = f"max 850-mb wind: {np.nanmax(np.hypot(u, v)) * 1.94384:.0f} kt"
        for lev, col in ((850, 'white'), (700, _H_UPPER)):
            h = _pick(fields, ('gh', 'hgt', 'HGT'), 'isobaricInhPa', lev)
            if h:
                la, lo, z = h
                leg_items.append(('line', col, f'{lev}-mb heights (dam)'))
                cs = ax.contour(lo, la, z / 10.0, levels=12, colors=col, linewidths=0.9,
                                transform=ccrs.PlateCarree(), zorder=2.6)
                try:
                    ax.clabel(cs, fmt='%d', fontsize=7, colors=col)
                except Exception:
                    fb_softfail.note_cosmetic_current('contour labels (frame)')
    elif product == 'vort':
        av = _pick(fields, ('absv', 'ABSV'), 'isobaricInhPa', 850)
        if av:
            la, lo, z = av
            pm = ax.pcolormesh(lo, la, z * 1e5, cmap=_open_top('inferno', '#FFFFFF'),
                               vmin=0, vmax=80,
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label = '850-mb absolute vorticity (10\u207b\u2075 s\u207b\u00b9)'
            cb_extend = 'max'
            stat_txt = f"max 850-mb vorticity: {np.nanmax(z) * 1e5:.0f} \u00d710\u207b\u2075 s\u207b\u00b9"
        for lev, col in ((850, 'white'), (500, _H_UPPER_ON_INFERNO)):
            h = _pick(fields, ('gh', 'hgt', 'HGT'), 'isobaricInhPa', lev)
            if h:
                la, lo, z = h
                leg_items.append(('line', col, f'Z{lev} heights (dam)'))
                ax.contour(lo, la, z / 10.0, levels=12, colors=col, linewidths=0.9,
                           transform=ccrs.PlateCarree(), zorder=2.6)
        f = _pick(fields, ('u',), 'isobaricInhPa', 850)
        g = _pick(fields, ('v',), 'isobaricInhPa', 850)
        if f and g:
            la, lo, u = f; _, _, v = g
            s = max(1, la.shape[0] // 24)
            ax.barbs(lo[::s, ::s], la[::s, ::s], u[::s, ::s] * 1.944, v[::s, ::s] * 1.944,
                     length=5, color='white', linewidth=0.6,
                     transform=ccrs.PlateCarree(), zorder=3.2)
            leg_items.append(('barb', 'white', '850-mb wind barbs (kt)'))
    elif product == 'sim_ir':
        print("[DEBUG] sim_ir renderer v16 (defensive eccodes message decode) ACTIVE")
        # REAL simulated BT first (HAFS SBTA16xx / legacy SBT12x, however the tables
        # spell it) -- this is the field that makes the plot read exactly like sat.py.
        _is_sat = str(path).endswith('_sat.grb2')
        f = _pick_bt(fields, sat_file=_is_sat)
        _synth = False
        if f is None and _is_sat:
            # The sat file yielded no usable IR (all-missing sensors for this
            # basin, or microwave-only). Mark it '.rejected' so fetch_field stops
            # probing it, then refetch the atm subset and continue with the
            # synthesis path -- the frame ALWAYS renders something.
            print("[DEBUG] sat file rejected -- falling back to atm subset + synthesis.")
            try:
                os.replace(path, path + '.rejected')
            except Exception:
                pass
            path = fetch_field(storm_id, model, product, cycle, tau, box, domain)
            fields = _open_grib(path) if path else {}
            if domain == 'parent' and fields:
                fields = _crop_fields(fields, box)
            if not fields:
                print("[DEBUG] Fallback atm fetch failed too."); plt.close(fig); return None
            f = _pick_bt(fields)
        if f is None:
            # SYNTHESIZED SATELLITE (last resort): built from the model's OWN
            # thermodynamics. NOT a binary RH>=85 switch (that posterizes the scene
            # into level-quantized rings + speckle) -- instead each level acts as a
            # semi-transparent cloud deck: emissivity ramps 0->1 over RH 70->95%, and
            # working surface-up each deck blends its T over what's beneath. Clear
            # columns keep the warm lowest-level T (dark ocean, like real IR).
            levs = sorted({l for (sn, t, l) in fields if t == 'isobaricInhPa'
                           and _pick(fields, ('t', 'TMP'), t, l)
                           and _pick(fields, ('r', 'rh', 'RH'), t, l)})
            if len(levs) >= 3:
                base_lev = max(levs)                       # lowest altitude available
                la, lo, bt0 = _pick(fields, ('t', 'TMP'), 'isobaricInhPa', base_lev)
                bt = np.array(bt0, dtype=float)
                ttop = None                                # coldest level T per column
                # SELF-CALIBRATING DECKS: fixed RH thresholds cannot survive this
                # zoo -- HWRF's pressure-level RH is water-relative (an ice-saturated
                # anvil reads only ~50-75%), HAFS's runs near 100% on the 2-km nest
                # but ~10-20 points LOWER on the smoothed 0.06-deg parent grid. One
                # absolute ramp therefore either misses the parent CDO (F030 parent
                # canopy stuck at -20..-35 C while the nest read -60..-82 C at the
                # SAME valid time -- pixel-verified) or floods the clear tropics
                # (the 'sheared' all-red frame). Fix: normalize each level by ITS
                # OWN in-domain 99th-percentile RH -- 'what saturation reads in this
                # file at this level' -- and ramp on the ratio, decks from 70% to
                # 95% of local saturation (identical to the old 70->95 ramp whenever
                # the post reads ~100 when cloudy). A level is cloud-capable only if
                # that percentile reaches 72% of ice saturation expressed in the
                # level's own units (es_i/es_w at the level's median T), which skips
                # genuinely dry levels WITHOUT punishing water-relative posts whose
                # physical ceiling aloft is only ~50-60%.
                _deck_dbg = []
                _esw = lambda t: 6.112 * np.exp(17.62 * t / (243.12 + t))
                for l in sorted(levs, reverse=True):       # low -> high decks
                    tt = np.asarray(_pick(fields, ('t', 'TMP'), 'isobaricInhPa', l)[2], float)
                    rr = np.asarray(_pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', l)[2], float)
                    ttop = tt if ttop is None else np.minimum(ttop, tt)
                    # WARM-CORE RH REPAIR: RH = e/es(T), and an intense TC's +10-15 K
                    # warm anomaly aloft QUADRUPLES es -- so on the smoothed parent
                    # grids a fully cloudy inner-core column reads only 30-40% RH and
                    # the decks refused to fire exactly at the storm center (the
                    # 2-deg 'clear' cavity in the F030 parent frame). Rescale RH to
                    # what the same vapor would read at the level's environmental
                    # (domain-median) temperature; ordinary air is untouched since
                    # its anomaly is ~0. A light smooth first kills the grid-scale
                    # RH shot noise that rendered the canopy as speckle.
                    tC = tt - 273.15
                    rr = _smooth2(rr, 1)
                    rr = np.minimum(rr * _esw(tC) / _esw(float(np.nanmedian(tC))), 110.0)
                    ref = float(np.nanpercentile(rr, 99))
                    _tm = float(np.nanmedian(tt)) - 273.15
                    _ri = float(np.exp(22.46 * _tm / (272.62 + _tm)
                                       - 17.62 * _tm / (243.12 + _tm))) if _tm < 0 else 1.0
                    if not np.isfinite(ref) or ref < 72.0 * _ri:
                        _deck_dbg.append(f"{l}:dry")
                        continue                           # no cloud at this level anywhere
                    _deck_dbg.append(f"{l}:{ref:.0f}")
                    fc = np.clip((rr / min(ref, 110.0) - 0.70) / 0.25, 0.0, 1.0) ** 1.5
                    bt = fc * tt + (1.0 - fc) * bt
                print("[DEBUG] sim_ir deck calibration (mb:p99RH, dry=skipped): "
                      + " ".join(_deck_dbg))
                # CONVECTION from the model's ACTUAL storms: RH alone is a moisture
                # picture (one smeared cirrus shield, no towers). Composite
                # reflectivity is where HAFS says deep convection IS. Precipitating
                # columns get pulled toward the coldest temperature in the column
                # (anvil top), with an overshoot kicker for intense cores -- so
                # eyewall and rainband towers punch through the canopy like real IR.
                rc = _pick(fields, ('refc', 'REFC'))
                if rc is not None and ttop is not None and np.shape(rc[2]) == np.shape(bt):
                    dbz = np.nan_to_num(np.asarray(rc[2], dtype=float),
                                        nan=0.0, posinf=0.0, neginf=0.0)
                    wz = 0.85 * np.clip((dbz - 20.0) / 30.0, 0.0, 1.0) ** 1.5  # 20->50 dBZ,
                    # capped at 0.85 so cores keep texture instead of one flat slab
                    push = np.clip((dbz - 50.0) / 10.0, 0.0, 1.0) * 4.0  # overshoot K
                    bt = wz * (ttop - push) + (1.0 - wz) * bt
                # CIRRUS CANOPY CLOSURE: detrainment spreads anvil LATERALLY, so a
                # low-shear CDO reads as ONE closed cold shield over eyewall, bands
                # and the warm-core region alike -- not a colony of cold speckles
                # with warm gaps. Neighborhood-minimum spread of the cold field
                # (~0.35 deg, grid-aware), blended 60/40 wherever the spread value
                # is colder than -30 C; genuinely clear air (nothing cold within
                # reach) is untouched, and the blowoff pass then streaks the closed
                # canopy downwind exactly as it does on real imagery.
                try:
                    _dxd = float(np.nanmedian(np.abs(np.diff(lo, axis=1))))
                    _k = int(np.clip(round(0.35 / max(_dxd, 1e-3)), 1, 12))
                except Exception:
                    _k = 4
                _sp = np.where(np.isfinite(bt), bt, 1e9)
                for _ in range(_k):
                    _pd = np.pad(_sp, 1, mode='edge')
                    _sp = np.min([_pd[_i:_i + _sp.shape[0], _j:_j + _sp.shape[1]]
                                  for _i in range(3) for _j in range(3)], axis=0)
                bt = np.where(_sp < 243.15, 0.6 * _sp + 0.4 * bt, bt)
                # OUTFLOW-LEVEL WIND (200 mb, 300 fallback) sculpts the anvil the way
                # it does on real imagery: (a) where the outflow DIVERGES the canopy
                # expands and cools a touch; (b) cirrus is advected DOWNWIND of each
                # core, streaking plumes instead of leaving symmetric blobs.
                uw = _pick(fields, ('u', 'UGRD'), 'isobaricInhPa', 200) \
                    or _pick(fields, ('u', 'UGRD'), 'isobaricInhPa', 300)
                vw = _pick(fields, ('v', 'VGRD'), 'isobaricInhPa', 200) \
                    or _pick(fields, ('v', 'VGRD'), 'isobaricInhPa', 300)
                if uw is not None and vw is not None \
                        and np.shape(uw[2]) == np.shape(bt):
                    u = np.nan_to_num(np.asarray(uw[2], float), nan=0.0,
                                      posinf=0.0, neginf=0.0)
                    v = np.nan_to_num(np.asarray(vw[2], float), nan=0.0,
                                      posinf=0.0, neginf=0.0)
                    # signed grid metrics in meters (rows may run N->S or S->N)
                    dy_m = np.gradient(la, axis=0) * 111000.0
                    dx_m = np.gradient(lo, axis=1) * 111000.0 * \
                        np.cos(np.radians(np.clip(la, -80, 80)))
                    dy_m = np.where(np.abs(dy_m) < 1.0, 1.0, dy_m)
                    dx_m = np.where(np.abs(dx_m) < 1.0, 1.0, dx_m)
                    # anvil expansion: up to 3 K extra cooling in strong divergence,
                    # only where a cold canopy already exists (never cools clear air)
                    div = np.nan_to_num(np.gradient(u, axis=1) / dx_m
                                        + np.gradient(v, axis=0) / dy_m, nan=0.0)
                    bt = np.where(bt < 243.15,
                                  bt - 3.0 * np.clip(div / 5e-5, 0.0, 1.0), bt)
                    # cirrus blowoff: ~40 min of downwind transport with decay
                    bt = _cirrus_blowoff(bt, u, v, dx_m, dy_m)
                # WINDOW-CHANNEL CLAMP: the GOES enhancement flips white->black at
                # 25.999 C then restarts LIGHT GRAY at 26 C (the warm-scene gray ramp).
                # Real Ch-14 BT never crosses that flip over tropical ocean because
                # atmospheric absorption shaves a few K off the skin temp -- but the
                # raw 1000-mb T here is 26-29 C, landing on the light-gray side and
                # rendering warm clear sky BRIGHTER than cooler cloud (the "inverted"
                # look). Cap the synthesized field just under the flip so the warm
                # scene stays on the dark end, exactly like real imagery in sat.py.
                bt = np.minimum(bt, 273.15 + 24.0)
                f = (la, lo, _smooth2(bt))
                _synth = True
        if f is None:
            print("[DEBUG] Simulated IR: no BT field and too few TMP/RH levels to "
                  "synthesize a cloud-top view."); plt.close(fig); return None
        la, lo, t = f
        _ircm, _irn, _irt = _goes_ir_cmap()
        pm = ax.pcolormesh(lo, la, t - 273.15, cmap=_ircm, norm=_irn,
                           shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
        cb_ticks = _irt
        cb_label = ('Synthesized IR cloud-top temp (\u00b0C)' if _synth
                    else 'Simulated IR brightness temp (\u00b0C)')
        stat_txt = f"coldest cloud top: {np.nanmin(t) - 273.15:.0f} \u00b0C"
    elif product == 'thetae_850':
        tt = _pick(fields, ('t', 'TMP'), 'isobaricInhPa', 850)
        rr = _pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', 850)
        if tt and rr:
            la, lo, tK = tt; _, _, rh = rr
            pm = ax.pcolormesh(lo, la, _theta_e(tK, rh, 850.0),
                               cmap=_open_top('turbo', '#FF00FF'),
                               vmin=320, vmax=380, shading='auto',
                               transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label = '850-mb theta-e (K)'; cb_extend = 'max'
            stat_txt = f"max \u03b8e: {np.nanmax(_theta_e(tK, rh, 850.0)):.0f} K"
        if _slp_contours(ax, fields):
            leg_items.append(('line', 'white', 'MSLP isobars (4 hPa)'))
    elif product == 'cape':
        f = _pick(fields, ('cape', 'CAPE'))
        if f:
            la, lo, c = f
            pm = ax.pcolormesh(lo, la, c, cmap=_open_top('plasma', '#FFFFFF'),
                               vmin=0, vmax=4000,
                               shading='auto', transform=ccrs.PlateCarree(), zorder=1.5)
            cb_label = 'Surface-based CAPE (J/kg)'; cb_extend = 'max'
            stat_txt = f"max CAPE: {np.nanmax(c):.0f} J/kg"
        if _slp_contours(ax, fields):
            leg_items.append(('line', 'white', 'MSLP isobars (4 hPa)'))

    ax.add_feature(cfeature.COASTLINE.with_scale('10m'), edgecolor=GLASS_ACCENT,
                   linewidth=1.2, zorder=3.0)
    ax.add_feature(cfeature.BORDERS.with_scale('10m'), edgecolor=GLASS_ACCENT,
                   linewidth=0.9, alpha=0.9, zorder=3.02)
    gl = ax.gridlines(draw_labels=True, linestyle='--', linewidth=0.7,
                      color='#7B7FD4', alpha=0.8, zorder=3.4)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 11, 'color': 'white', 'path_effects': TEXT_OUTLINE}
    gl.ylabel_style = {'size': 11, 'color': 'white', 'path_effects': TEXT_OUTLINE}
    # Small on purpose: at 22 pt the star hid the 850/700 centers it sits
    # beside, and that offset IS the vortex tilt.
    ax.plot(c_lon, c_lat, marker='*', markersize=11, markerfacecolor='#FF4E2E',
            markeredgecolor='black', markeredgewidth=0.7,
            transform=ccrs.PlateCarree(), zorder=6.0, linestyle='None')
    if np.isfinite(c_slp):
        ax.text(c_lon, c_lat - half_deg * 0.30, f"{name}  \u00b7  min {c_slp:.0f} hPa",
                color='white', fontsize=13, fontweight='bold', ha='center', va='top',
                path_effects=TEXT_OUTLINE, transform=ccrs.PlateCarree(), zorder=6.5)
    if stat_txt:
        # headline number: small, cyan, thin black outline, bottom-left corner
        ax.text(0.012, 0.014, stat_txt, transform=ax.transAxes, color=GLASS_ACCENT,
                fontsize=10, fontweight='bold', ha='left', va='bottom', zorder=6.6,
                path_effects=[pe.withStroke(linewidth=1.6, foreground='black'), pe.Normal()])

    # ---- bottom-right symbology legend (colorbar content intentionally excluded) ----
    from matplotlib.lines import Line2D
    _lh = [Line2D([0], [0], linestyle='none', marker='*', markersize=11,
                  markerfacecolor='#FF4E2E', markeredgecolor='black', markeredgewidth=0.7)]
    _ll = [c_what]
    _seen = set()
    for _kind, _col, _lab in leg_items:
        if _lab in _seen:
            continue
        _seen.add(_lab)
        if _kind == 'barb':
            _lh.append(Line2D([0], [0], linestyle='none', marker='$\u21c0$',
                              markersize=15, color=_col))
        else:
            _lh.append(Line2D([0], [0], color=_col, lw=1.5))
        _ll.append(_lab)
    _lg = ax.legend(_lh, _ll, loc='lower right', fontsize=8.5, facecolor=GLASS_FILL,
                    edgecolor=GLASS_ACCENT, framealpha=0.88, borderpad=0.7,
                    handlelength=1.7, labelspacing=0.5)
    _lg.set_zorder(7.0)
    _lg.get_frame().set_linewidth(1.6)
    for _t in _lg.get_texts():
        _t.set_color('white')
        _t.set_path_effects([pe.withStroke(linewidth=1.4, foreground='black'), pe.Normal()])

    _geo = _geo_labels()
    if _geo is not None:
        try:
            # fence=False: this tight, isobar-dense storm-core view otherwise dodges
            # nearly every place name away; disabling the data-text fences lets the
            # full gazetteer (Guam, Saipan, Rota, Pagan, ...) show. Name-vs-name
            # declutter still applies, so labels won't pile up on each other.
            _geo(ax, fence=False)
        except Exception as _ge:
            print(f"[DEBUG] geo labels skipped ({_ge})")

    if pm is not None:
        # settle cartopy's aspect-corrected layout, then hang the colorbar off the map's
        # FINAL box so the bar is exactly the map's height, top and bottom aligned.
        try:
            fig.canvas.draw()
        except Exception:
            pass
        _mp = ax.get_position()
        cax = fig.add_axes([_mp.x1 + 0.012, _mp.y0, 0.018, _mp.height])
        cb = fig.colorbar(pm, cax=cax, ticks=cb_ticks, extend=cb_extend)
        cb.set_label(cb_label, color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
        cb.ax.tick_params(labelcolor='white', labelsize=9)
        try:
            cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(2.0)
        except Exception:
            pass

    _style_map_frame(ax)
    tag = 'analysis' if tau == 0 else f'F{tau:03d}'
    _mdl = md['label'] + ('-Parent' if domain == 'parent' else '')
    _header(ax, f"{_mdl} \u2014 {name} \u00b7 {pd_['label']} ({tag})",
                        f"init {cycle:%Hz %b %d} \u00b7 valid {valid:%H%MZ %b %d %Y}")
    out = save_to or os.path.join(output_dir,
        f"{storm_id}_{model}{'_parent' if domain == 'parent' else ''}"
        f"_{product}_f{tau:03d}_{cycle:%Y%m%d%H}.png")
    os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
    if draw_dynamic_background and not _lite():
        draw_dynamic_background(fig, panels=None)
    fig.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"[DEBUG] Mesoscale frame saved to: {out}")
    return out


def _render_xsect(fields, storm_id, name, md, pd_, cycle, tau, valid,
                  c_lat, c_lon, half_deg, output_dir, save_to):
    """Storm-centered west-east vertical slice: RH fill + theta-e contours."""
    levs = sorted({l for (sn, t, l) in fields
                   if t == 'isobaricInhPa' and _pick(fields, ('r', 'rh', 'RH'), t, l)},
                  reverse=True)
    if len(levs) < 4:
        print("[DEBUG] Cross-section needs the pressure-level stack; too few levels decoded.")
        return None
    ref = _pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', levs[0])
    la, lo, _ = ref
    jrow = int(np.nanargmin(np.abs(la[:, la.shape[1] // 2] - c_lat)))
    xs = lo[jrow]
    keep = np.abs(xs - c_lon) <= half_deg
    RH = np.array([_pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', l)[2][jrow][keep] for l in levs])
    TE = None
    try:
        TE = np.array([_theta_e(_pick(fields, ('t', 'TMP'), 'isobaricInhPa', l)[2][jrow][keep],
                                _pick(fields, ('r', 'rh', 'RH'), 'isobaricInhPa', l)[2][jrow][keep],
                                float(l)) for l in levs])
    except Exception:
        pass
    # ---- SMOOTH VERTICAL BLEND -----------------------------------------------------
    # The fetch carries only ~8 discrete pressure levels; drawn raw, pcolormesh renders
    # them as thick banded slabs with hard seams. Interpolate every column onto a fine
    # log-p grid (75 levels) and apply a light 3-point smoothing along the slice, then
    # gouraud-shade -- the moisture curtain reads as one continuous field.
    p_src = np.asarray(levs, dtype=float)              # e.g. [1000, 925, ..., 200]
    logp_asc = np.log(p_src[::-1])                     # ascending in log-p
    p_fine = np.exp(np.linspace(logp_asc[0], logp_asc[-1], 75))
    logp_fine = np.log(p_fine)
    ncol = RH.shape[1]
    RHf = np.empty((p_fine.size, ncol))
    TEf = np.empty_like(RHf) if TE is not None else None
    for j in range(ncol):
        RHf[:, j] = np.interp(logp_fine, logp_asc, RH[::-1, j])
        if TEf is not None:
            TEf[:, j] = np.interp(logp_fine, logp_asc, TE[::-1, j])
    _k = np.array([0.25, 0.5, 0.25])
    RHf = np.apply_along_axis(lambda r: np.convolve(r, _k, mode='same'), 1, RHf)
    if TEf is not None:
        TEf = np.apply_along_axis(lambda r: np.convolve(r, _k, mode='same'), 1, TEf)

    fig = plt.figure(figsize=(12.5, 9.0), facecolor='#262626')
    ax = fig.add_axes([0.075, 0.09, 0.85, 0.84 if _lite() else 0.80])
    ax.set_facecolor('#0E151D')
    X, Y = np.meshgrid(xs[keep], p_fine)
    pm = ax.pcolormesh(X, Y, RHf, cmap='BrBG', vmin=0, vmax=100, shading='gouraud')
    if TEf is not None:
        cs = ax.contour(X, Y, TEf, levels=np.arange(310, 385, 5), colors='white', linewidths=0.9)
        try:
            ax.clabel(cs, fmt='%d', fontsize=7.5, colors='white')
        except Exception:
            fb_softfail.note_cosmetic_current('contour labels (xsect)')
    ax.axvline(c_lon, color='#FF4E2E', lw=2.0, alpha=0.9)
    from matplotlib.lines import Line2D as _L2
    _lg = ax.legend([_L2([0], [0], color='#FF4E2E', lw=2.0),
                     _L2([0], [0], color='white', lw=1.2)],
                    ['Storm-center longitude', '\u03b8e contours (K)'],
                    loc='lower right', fontsize=8.5, facecolor=GLASS_FILL,
                    edgecolor=GLASS_ACCENT, framealpha=0.88, borderpad=0.7)
    _lg.set_zorder(7.0)
    _lg.get_frame().set_linewidth(1.6)
    for _t in _lg.get_texts():
        _t.set_color('white')
        _t.set_path_effects([pe.withStroke(linewidth=1.4, foreground='black'), pe.Normal()])
    ax.invert_yaxis(); ax.set_yscale('log')
    ax.set_yticks([1000, 850, 700, 500, 400, 300, 200, 150])
    ax.get_yaxis().set_major_formatter(plt.ScalarFormatter())
    ax.set_ylabel('Pressure (hPa)', color='#00BFFF', weight='bold', path_effects=TEXT_OUTLINE)
    ax.set_xlabel('Longitude (\u00b0E)', color='#00BFFF', weight='bold', path_effects=TEXT_OUTLINE)
    ax.tick_params(colors='white')
    for s in ax.spines.values():
        s.set_edgecolor(GLASS_ACCENT); s.set_linewidth(2.0)
    _mp = ax.get_position()
    cax = fig.add_axes([_mp.x1 + 0.012, _mp.y0, 0.018, _mp.height])
    cb = fig.colorbar(pm, cax=cax)
    cb.set_label('RH (%)', color=GLASS_ACCENT, weight='bold', path_effects=TEXT_OUTLINE)
    cb.ax.tick_params(labelcolor='white', labelsize=9)
    try:
        cb.outline.set_edgecolor(GLASS_ACCENT); cb.outline.set_linewidth(2.0)
    except Exception:
        pass
    tag = 'analysis' if tau == 0 else f'F{tau:03d}'
    _header(ax, f"{md['label']} \u2014 {name} W-E cross section ({tag})",
                        f"init {cycle:%Hz %b %d} \u00b7 valid {valid:%H%MZ %b %d %Y} "
                        f"\u00b7 RH fill \u00b7 \u03b8e contours \u00b7 slice at {c_lat:.1f}\u00b0N")
    out = save_to or os.path.join(output_dir,
        f"{storm_id}_{'hfsa' if md['label']=='HAFS-A' else md['label'].lower()}_xsect_f{tau:03d}_{cycle:%Y%m%d%H}.png")
    os.makedirs(os.path.dirname(out) or '.', exist_ok=True)
    if draw_dynamic_background and not _lite():
        draw_dynamic_background(fig, panels=None)
    fig.savefig(out, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"[DEBUG] Mesoscale frame saved to: {out}")
    return out


# ---- animation: numbered frames + MP4 + the sat.py ANIM_* protocol -----------------------
def animate(storm_id, model, product, cycle, step=6, fps=8, start=0, end=None,
            output_dir=OUTPUT_DIR, domain='storm'):
    """Render frames for taus in [start, end] (default: the full 0..max_tau run) --
    so 'first half', 'last 2/3', or any custom slice of the run can be saved on its
    own. start/end are clamped to the model's horizon and snapped to the tau grid."""
    md = MODELS[model]
    end = md['max_tau'] if end is None else min(int(end), md['max_tau'])
    start = max(0, int(start))
    _step = max(step, md['step'])
    start -= start % md['step']            # snap onto the model's output grid
    _mtag = f"{model}_parent" if domain == 'parent' else model
    run_dir = os.path.join(output_dir,
                           f"meso_anim_{storm_id}_{_mtag}_{product}_{cycle:%Y%m%d%H}"
                           f"_f{start:03d}-f{end:03d}")
    os.makedirs(run_dir, exist_ok=True)
    base_tag = f"{_mtag}_{product}"
    # This run_dir is REUSED for identical parameter sets (sat.py timestamps its
    # folders instead). The GUI flip-player plays every PNG it finds in the
    # manifest folder -- and ffmpeg's %03d input reads sequentially -- so purge
    # stale frames from any earlier run before rendering, or a shorter re-run
    # would loop leftover frames from the previous one.
    for _old in os.listdir(run_dir):
        if _old.startswith(f"{base_tag}_") and _old.lower().endswith(".png"):
            try:
                os.remove(os.path.join(run_dir, _old))
            except OSError:
                pass
    frames, k = [], 0
    # FROM `start`, every `_step`. The grid used to be anchored at tau 0 and
    # the slice taken out of it, so "from f006, every 12" quietly animated
    # f012, f024, ... — frames the asker had not asked for, and not the one
    # they named first. The snap above keeps `start` on the model's own
    # output grid, which is the only anchoring the model imposes.
    taus = [t for t in range(start, md['max_tau'] + 1, _step) if t <= end]
    if not taus:
        print(f"[DEBUG] Empty tau range f{start:03d}-f{end:03d}."); return None
    print(f"[DEBUG] Animating {md['label']} {product}: F{taus[0]:03d}..F{taus[-1]:03d} "
          f"every {_step} h ({len(taus)} frames).")
    for i, tau in enumerate(taus):
        print(f"PROGRESS {0.02 + 0.85 * i / max(len(taus) - 1, 1):.3f} "
              f"Rendering F{tau:03d}...", flush=True)
        p = render_frame(storm_id, model, product, cycle, tau, domain=domain,
                         save_to=os.path.join(run_dir, f"{base_tag}_{k:03d}.png"))
        if p:
            frames.append(p); k += 1
    if not frames:
        print("[DEBUG] No frames produced; nothing to animate.")
        return None
    mp4_path, mp4_note = "", ""
    exe = _find_ffmpeg()
    if not exe:
        mp4_note = "ffmpeg not found. Install ffmpeg, or: pip install imageio-ffmpeg"
        print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
    else:
        mp4_path = os.path.join(run_dir, f"anim_{base_tag}.mp4")
        try:
            h0, w0 = mpimg.imread(frames[0]).shape[:2]
            w0 -= w0 % 2; h0 -= h0 % 2
            vf = (f"scale={w0}:{h0}:force_original_aspect_ratio=decrease,"
                  f"pad={w0}:{h0}:(ow-iw)/2:(oh-ih)/2:color=#1A1A1A")
        except Exception:
            vf = "pad=ceil(iw/2)*2:ceil(ih/2)*2"
        cmd = [exe, "-y", "-framerate", str(fps),
               "-i", os.path.join(run_dir, f"{base_tag}_%03d.png"),
               "-vf", vf, "-c:v", "libx264", "-crf", "18", "-pix_fmt", "yuv420p", mp4_path]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True)
        except subprocess.CalledProcessError as e:
            mp4_note = f"ffmpeg failed: {((e.stderr or '').strip()[-300:]) or 'unknown'}"
            mp4_path = ""
            print(f"ANIM_MP4_NOTE {mp4_note}", flush=True)
    print(f"ANIM_FRAMES_DIR {os.path.abspath(run_dir)}")
    print(f"ANIM_FRAME_COUNT {len(frames)}")
    print(f"ANIM_FPS {fps}")
    print(f"ANIM_MP4 {mp4_path}", flush=True)
    if frames:
        print(f"[DEBUG] Mesoscale animation last frame saved to: {frames[-1]}")
    return run_dir


def parse_hours(tok, max_tau=126):
    """'0,6,12' or '0-126/6' (or '24-96', every 6) -> a sorted list of taus."""
    tok = (tok or '').strip()
    m = re.fullmatch(r'(\d{1,3})-(\d{1,3})(?:/(\d{1,2}))?', tok)
    if m:
        a, b, st = int(m.group(1)), int(m.group(2)), int(m.group(3) or 6)
        hrs = range(a, b + 1, max(1, st))
    else:
        hrs = [int(t) for t in tok.split(',') if t.strip().isdigit()]
    return sorted({h for h in hrs if 0 <= h <= max_tau})


# The frames' look, in the fan's folder name. fan() skips any hour already on
# disk, so a renderer change that must redraw built frames bumps this -- the
# rota's index rename alone just re-announced the old PNGs (2026-09-24).
# Bump fb_tm_rota.INDEX with it.
FAN_LOOK = 2


def fan(storm_id, model, product, cycle, hours, output_dir=OUTPUT_DIR,
        domain='storm'):
    """Render a set of forecast hours as a BROWSABLE stack, for the Tropical
    Models page: one PNG per hour, named BY the hour (f006.png), in a folder
    named by the run. Unlike animate() nothing is purged, numbered or encoded --
    the page flips through whatever hours exist, and a later call fills in more
    of the same folder. Each hour is announced the moment it is on disk:

        FAN_RUN 2026091806
        ANIM_FRAME <index> <hour> <path>

    An hour the model has not posted yet simply yields no line; the caller
    asks again later. Hours already on disk are announced without rendering."""
    md = MODELS[model]
    _mtag = f"{model}_parent" if domain == 'parent' else model
    run_dir = os.path.join(output_dir,
                           f"tm_{storm_id}_{_mtag}_{product}_{cycle:%Y%m%d%H}_look{FAN_LOOK}")
    os.makedirs(run_dir, exist_ok=True)
    print(f"FAN_RUN {cycle:%Y%m%d%H}", flush=True)
    print(f"FAN_DIR {os.path.abspath(run_dir)}", flush=True)
    taus = [t for t in hours if t <= md['max_tau'] and t % md['step'] == 0]
    done = 0
    for i, tau in enumerate(taus):
        print(f"PROGRESS {0.02 + 0.95 * i / max(len(taus), 1):.3f} "
              f"Rendering F{tau:03d}...", flush=True)
        out = os.path.join(run_dir, f"f{tau:03d}.png")
        if not (os.path.isfile(out) and os.path.getsize(out) > 4000):
            tmp = out[:-4] + '.part.png'
            try:
                p = render_frame(storm_id, model, product, cycle, tau,
                                 domain=domain, save_to=tmp)
            except Exception as e:                         # one bad hour, not the fan
                print(f"[DEBUG] F{tau:03d} failed: {e}")
                p = None
            if not p or not os.path.isfile(tmp):
                continue
            os.replace(tmp, out)                # the page never sees half a PNG
        print(f"ANIM_FRAME {i} {tau} {os.path.abspath(out)}", flush=True)
        done += 1
    print(f"FAN_DONE {done} of {len(taus)}", flush=True)
    return run_dir


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__); return
    verb = a[0].lower()
    if verb == 'cycles':
        list_cycles(a[1].upper(), _split_model(a[2] if len(a) > 2 else 'hfsa')[0])
        if cycles_unknown():
            sys.exit(1)
        return
    if verb == 'products':
        for k, v in PRODUCTS.items():
            print(f"{k:14s} {v['label']}")
        return
    storm_id, product = a[1].upper(), a[3].lower()
    model, domain = _split_model(a[2])
    cyc = datetime.strptime(a[4], '%Y%m%d%H').replace(tzinfo=timezone.utc) if len(a) > 4 and a[4].lower() != 'latest' \
        else (list_cycles(storm_id, model) or [None])[0]
    if cyc is None:
        if cycles_unknown():
            print("SCRIPT FAILED: NOMADS did not answer the cycle probe, so "
                  "whether this storm has a run is unknown.", flush=True)
            sys.exit(1)
        print("[DEBUG] No available cycles found on NOMADS for this storm/model.")
        print(f"NOTHING_TO_MAKE {NOTHING_SAID}", flush=True)
        sys.exit(EXIT_NOTHING)
    if verb == 'plot':
        render_frame(storm_id, model, product, cyc, int(a[5]) if len(a) > 5 else 0,
                     domain=domain)
    elif verb == 'fan':
        fan(storm_id, model, product, cyc,
            parse_hours(a[5] if len(a) > 5 else '0-126/6', MODELS[model]['max_tau']),
            domain=domain)
    elif verb == 'anim':
        start, end = 0, None
        if len(a) > 7 and re.fullmatch(r'\d{1,3}-\d{1,3}', a[7]):
            start, end = (int(x) for x in a[7].split('-'))
        animate(storm_id, model, product, cyc,
                step=int(a[5]) if len(a) > 5 else 6,
                fps=int(a[6]) if len(a) > 6 else 8, start=start, end=end,
                domain=domain)
    else:
        print(__doc__)


if __name__ == '__main__':
    main()
