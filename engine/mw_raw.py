"""
mw_raw.py -- FrostByte's own passive-microwave imagery, from brightness temps
=============================================================================

The NRL Tropical Cyclone Web (sat_tcweb.py) only serves FINISHED pictures:
NRL's title, NRL's grid, NRL's colorbar, baked into a webp. There is no clean
layer, no GeoTIFF, no data behind them (the tcweb4 API is active-storms,
status, products, products/summary, track and overpass -- checked
2026-09-24). Cropping their title off and framing what is left in a FrostByte
theme looks exactly like that.

So this module does what NRL itself does: it fetches the satellite's
calibrated brightness temperatures, grids the swath onto a storm-centered
box, and draws it -- in FrostByte's own looks, with FrostByte's own colorbar,
coastlines and header.

Sources
-------
  ATMS   Suomi-NPP / NOAA-20 / NOAA-21, from NOAA's open-data buckets on AWS
         (noaa-nesdis-{snpp,n20,n21}-pds, ATMS-SDR + ATMS-SDR-GEO). No key;
         granules land ~6 min after the scan. 88.2 / 165.5 / 183 GHz at
         ~16 km, 23.8 / 31.4 GHz at ~74 km.
  GPM 1C NASA PPS near-real-time 1C (common-calibrated Tb): GMI, AMSR3, MWI,
         SSMIS, ATMS, MHS. The sharp 89/91 and 37 GHz imagers. Needs a free
         PPS registration (the registered e-mail is both user and password);
         see mw_gpm.py.

Pipeline:  storm track (b-deck) -> predicted passes (TLE, sat_tcweb) ->
           granules in the time window -> FOVs inside the box -> gridded Tb
           -> product (a channel, a PCT, or a composite) -> rendered PNG.

Run standalone:  python engine/mw_raw.py --help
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
# --- end FrostByte paths ---
import io
import json
import math
import os
import re
import sys
import threading
import time
import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import numpy as np

UTC = timezone.utc
CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "mw_raw")
USER_AGENT = "Mozilla/5.0 Frostbyte/1.0"


def _dbg(msg):
    print(f"[mw_raw] {msg}", file=sys.stderr, flush=True)


# =============================================================================
#  Sensors and products
# =============================================================================
# ATMS channel numbers are 1-based in the literature; the SDR's last axis is
# 0-based. QV/QH: quasi-vertical / quasi-horizontal (the polarization rotates
# with scan angle -- ATMS has no true V/H pair, so no PCT and no NRL-style
# 89/37 color composites from it).
ATMS_CHANNELS = {
    "23": (1, "23.8 GHz QV"),
    "31": (2, "31.4 GHz QV"),
    "88": (16, "88.2 GHz QV"),
    "165": (17, "165.5 GHz QH"),
    "183-7": (18, "183.31±7 GHz QH"),
    "183-3": (20, "183.31±3 GHz QH"),
    "183-1": (22, "183.31±1 GHz QH"),
}

ATMS_PLATFORMS = {
    # platform (sat_tcweb.PLATFORM_TLE key) -> (bucket, file-name satellite code, label)
    "npp": ("noaa-nesdis-snpp-pds", "npp", "Suomi-NPP"),
    "noaa-20": ("noaa-nesdis-n20-pds", "j01", "NOAA-20"),
    "noaa-21": ("noaa-nesdis-n21-pds", "j02", "NOAA-21"),
}

# One entry per product the renderer draws. `kind` picks the colortable;
# `atms` names the ATMS channel feeding it (None = no ATMS version), and
# `gpm` the (swath group, channel) recipe per 1C sensor (mw_gpm.py).
PRODUCTS = {
    "89": dict(label="89 GHz", kind="ice", atms="88",
               desc="Ice scattering: deep convection, eyewall and rainbands "
                    "through the cirrus canopy. Cold = more precipitation ice."),
    "89pct": dict(label="89 GHz PCT", kind="ice", atms=None,
                  desc="Polarization-corrected 89 GHz (1.818 V - 0.818 H, "
                       "Spencer et al. 1989): the ocean's polarization "
                       "cancelled so only ice scattering is left."),
    "37": dict(label="37 GHz", kind="rain", atms="31",
               desc="Low-frequency emission: liquid rain warms the scene over "
                    "the radiatively cold ocean; the low-level ring and "
                    "shallow rainbands the 89 GHz ice hides."),
    "37pct": dict(label="37 GHz PCT", kind="pct37", atms=None,
                  desc="Polarization-corrected 37 GHz (2.18 V - 1.18 H, Cecil "
                       "& Chronis 2018): the low-level eyewall ring."),
    "color37": dict(label="37 GHz color", kind="color37", atms=None,
                    desc="NRL-style 37 GHz composite (R=PCT, G=V, B=H): cyan "
                         "low clouds / rain rings, pink deep convection."),
    "color89": dict(label="89 GHz color", kind="color89", atms=None,
                    desc="NRL-style 89 GHz composite (R=PCT, G=V, B=H)."),
    "165": dict(label="165 GHz", kind="ice165", atms="165",
                desc="Stronger ice scattering than 89 GHz, at the same ~16 km "
                     "on ATMS: the sharpest deep-convection view ATMS has."),
    "183-7": dict(label="183±7 GHz", kind="wv", atms="183-7",
                  desc="Water-vapor sounding channel peaking low in the "
                       "troposphere; deep convection shows as cold scattering."),
    "183-3": dict(label="183±3 GHz", kind="wv", atms="183-3",
                  desc="Mid-tropospheric water vapor; convective towers "
                       "punch through as cold spots."),
    "23": dict(label="23.8 GHz", kind="rain", atms="23",
               desc="Water-vapor line: total column moisture and heavy rain."),
    "183-1": dict(label="183±1 GHz", kind="wv", atms="183-1",
                  desc="Upper-tropospheric water vapor; only the tallest "
                       "convective towers reach it."),
    "89H": dict(label="89 GHz H", kind="ice", atms=None,
                desc="89 GHz horizontal: the ocean is radiatively cold, so "
                     "ice scattering and low-level rain both stand out."),
    "37H": dict(label="37 GHz H", kind="rain", atms=None,
                desc="37 GHz horizontal: rain emission over the cold ocean "
                     "-- the low-level rainbands and eyewall."),
    "ascat": dict(label="ASCAT 10 m winds", kind="wind", atms=None,
                  desc="Scatterometer ocean-surface wind vectors at 12.5 km "
                       "(MetOp-B/C, OSI SAF / KNMI): wind radii, the "
                       "low-level center. Saturates low in a hurricane core."),
}
# What the conical imagers (GMI / AMSR2 / SSMIS via NASA PPS, mw_gpm.py) can
# make: a true V/H pair at 89 (SSMIS: 91) and 37 GHz.
GPM_PRODUCTS = ("89", "89H", "89pct", "color89", "37", "37H", "37pct",
                "color37", "165", "183-1", "183-3", "183-7")
RGB_PRODUCTS = ("color89", "color37")
# The composites' key, in words: there is no scale for an RGB.
RGB_KEY = {
    "color89": "red: deep convection (ice)  ·  cyan / green: low cloud, "
               "land  ·  blue: clear ocean",
    "color37": "cyan: rain, the low-level eyewall ring  ·  pink: deep "
               "convection  ·  dark: clear ocean  ·  white: land",
}


# =============================================================================
#  Colortables
# =============================================================================
# The breakpoints are the physically meaningful ones every microwave analyst
# reads by (the same ones NRL's 89 GHz table marks: 180, 212, 228, 254,
# 280 K), so a FrostByte image reads like the imagery a forecaster already
# knows -- in FrostByte's own colors.
_TABLES = {
    # 89 GHz ice scattering: cold (lots of precipitation ice) is hot color.
    "ice": (130.0, 300.0, [
        (130, "#ffffff"), (160, "#f0a0ff"), (180, "#b0107a"),
        (195, "#e8132b"), (212, "#ff7a1a"), (228, "#ffe14d"),
        (240, "#8ee04a"), (254, "#1fbf6a"), (264, "#1fc4e8"),
        (274, "#2f6fe0"), (284, "#1d2f8f"), (300, "#262b38")]),
    # 165 GHz: the same idea, reaching much colder.
    "ice165": (90.0, 290.0, [
        (90, "#ffffff"), (120, "#f0a0ff"), (150, "#b0107a"),
        (170, "#e8132b"), (190, "#ff7a1a"), (210, "#ffe14d"),
        (228, "#8ee04a"), (244, "#1fbf6a"), (256, "#1fc4e8"),
        (268, "#2f6fe0"), (278, "#1d2f8f"), (290, "#262b38")]),
    # Emission channels over ocean: the cold sea is dark, rain warms it.
    "rain": (160.0, 290.0, [
        (160, "#0b0d12"), (185, "#1d2f8f"), (205, "#2f6fe0"),
        (222, "#1fc4e8"), (238, "#1fbf6a"), (252, "#8ee04a"),
        (264, "#ffe14d"), (274, "#ff7a1a"), (282, "#e8132b"),
        (290, "#ffffff")]),
    "pct37": (230.0, 290.0, [
        (230, "#b0107a"), (250, "#e8132b"), (262, "#ff7a1a"),
        (270, "#ffe14d"), (276, "#8ee04a"), (281, "#1fc4e8"),
        (286, "#2f6fe0"), (290, "#1d2f8f")]),
    "wv": (180.0, 290.0, [
        (180, "#ffffff"), (200, "#b0107a"), (215, "#e8132b"),
        (230, "#ff7a1a"), (242, "#ffe14d"), (252, "#8ee04a"),
        (262, "#1fc4e8"), (272, "#2f6fe0"), (282, "#1d2f8f"),
        (290, "#262b38")]),
}


# 10 m wind in knots: the house table (tropical/meso_wpac.py's), with the
# breaks a forecaster reads wind radii by (34 / 50 / 64 kt).
WIND_KT_BREAKS = [0, 20, 34, 50, 64, 83, 96, 113, 137, 170]
WIND_KT_COLORS = ['#3B4A5A', '#5C7A99', '#00FA9A', '#7FE07F', '#FFD700',
                  '#FFA500', '#FF4500', '#DA70D6', '#FF00FF']


def wind_colormap():
    from matplotlib.colors import BoundaryNorm, ListedColormap
    cmap = ListedColormap(WIND_KT_COLORS)
    cmap.set_bad((0, 0, 0, 0))
    return cmap, BoundaryNorm(WIND_KT_BREAKS, len(WIND_KT_COLORS))


def colormap(kind):
    """(cmap, vmin, vmax) for a scalar product kind."""
    from matplotlib.colors import LinearSegmentedColormap
    lo, hi, stops = _TABLES[kind]
    pts = [((v - lo) / (hi - lo), c) for v, c in stops]
    cmap = LinearSegmentedColormap.from_list(f"fb_mw_{kind}", pts, N=512)
    cmap.set_bad((0, 0, 0, 0))
    return cmap, lo, hi


def colortable_ticks(kind):
    """The labelled breakpoints for a colorbar."""
    return [v for v, _c in _TABLES[kind][2]]


# =============================================================================
#  Storm track
# =============================================================================
_NHC_BTK = "https://ftp.nhc.noaa.gov/atcf/btk"
_RAL = "https://hurricanes.ral.ucar.edu/repository/data/bdecks_open"


def _latlon(tok):
    """'164N' / '1030W' -> signed degrees."""
    tok = tok.strip()
    v = float(tok[:-1]) / 10.0
    return -v if tok[-1] in "SW" else v


_NAMES = {}           # sid -> storm name off its b-deck


def parse_bdeck_track(text, sid=None):
    """ATCF b-deck text -> [(datetime, lat, lon, vmax)] sorted, one per DTG.
    The storm's name (last real one on the deck) lands in _NAMES[sid]."""
    rows = {}
    for ln in (text or "").splitlines():
        p = [s.strip() for s in ln.split(",")]
        if len(p) < 9 or p[4] not in ("BEST", "CARQ"):
            continue
        try:
            t = datetime.strptime(p[2][:10], "%Y%m%d%H").replace(tzinfo=UTC)
            lat, lon = _latlon(p[6]), _latlon(p[7])
        except (ValueError, IndexError):
            continue
        if t in rows and p[4] != "BEST":
            continue
        try:
            vmax = float(p[8])
        except ValueError:
            vmax = float("nan")
        rows[t] = (t, lat, lon, vmax)
        if sid and len(p) > 27 and p[27]:
            cand = p[27].upper()
            if not cand.isdigit() and cand not in ("INVEST", "NONAME") \
                    and not cand.startswith("GENESIS"):
                _NAMES[sid] = cand
    return [rows[t] for t in sorted(rows)]


def resolve_sid(query):
    """'EP172026' / 'ep172026' / '17E' / 'POLO' -> 'ep172026', or None.
    An ATCF id is taken as is; anything else is looked up against NRL's
    active-storm list (sat_tcweb.resolve_storm), which knows designations
    and names."""
    q = str(query or "").strip()
    if re.match(r"^[A-Za-z]{2}\d{6}$", q):
        return q.lower()
    try:
        import sat_tcweb as T
        hit = T.resolve_storm(q)
    except Exception:                                        # noqa: BLE001
        hit = None
    if hit is None:
        print(f"SCRIPT FAILED: no active storm matches '{q}'.")
        return None
    return hit["id"].lower()


def storm_name(sid):
    """The storm's name off its b-deck ('' when it has none yet)."""
    storm_track(sid)
    return _NAMES.get(sid.lower(), "")


_TRACKS = {}          # sid -> (monotonic, track)


def storm_track(sid, session=None):
    """Best track for a storm id like 'ep172026', newest last. NHC's btk for
    AL/EP/CP, UCAR RAL's open b-decks for everyone. Cached 20 minutes."""
    sid = sid.lower()
    hit = _TRACKS.get(sid)
    if hit and time.monotonic() - hit[0] < 1200:
        return hit[1]
    import requests
    basin, num, year = sid[:2], sid[2:4], sid[4:8]
    urls = []
    if basin in ("al", "ep", "cp"):
        urls.append(f"{_NHC_BTK}/b{sid}.dat")
    urls += [f"{_RAL}/{year}/b{sid}.dat", f"{_RAL}/b{sid}.dat"]
    track = []
    for url in urls:
        try:
            r = requests.get(url, timeout=20, headers={"User-Agent": USER_AGENT})
            if r.status_code == 200 and r.text.count(",") > 10:
                track = parse_bdeck_track(r.text, sid)
                if len(track) >= 2:
                    break
        except Exception as e:                               # noqa: BLE001
            _dbg(f"b-deck {url}: {type(e).__name__}")
    _TRACKS[sid] = (time.monotonic(), track)
    return track


def center_at(track, t, fallback=None):
    """Storm center (lat, lon) at time `t`: interpolated between fixes,
    extrapolated from the last two past the newest (capped at 18 h, which is
    as far as a pass list reaches past a b-deck that has gone quiet)."""
    if not track:
        return fallback
    if len(track) == 1 or t <= track[0][0]:
        return track[0][1], track[0][2]
    for a, b in zip(track, track[1:]):
        if a[0] <= t <= b[0]:
            f = (t - a[0]).total_seconds() / max(1.0, (b[0] - a[0]).total_seconds())
            dlon = ((b[2] - a[2] + 180) % 360) - 180
            return a[1] + f * (b[1] - a[1]), a[2] + f * dlon
    a, b = track[-2], track[-1]
    dt_h = min(18.0, (t - b[0]).total_seconds() / 3600.0)
    span = max(1.0, (b[0] - a[0]).total_seconds() / 3600.0)
    dlon = ((b[2] - a[2] + 180) % 360) - 180
    return b[1] + (b[1] - a[1]) * dt_h / span, b[2] + dlon * dt_h / span


# =============================================================================
#  Passes
# =============================================================================
def find_passes(sid, hours=30, platforms=None, now=None, margin_km=150.0,
                storm=None):
    """Predicted passes of the ATMS birds over the storm in the last `hours`,
    newest first. Each: {platform, closest (UTC), min_dist_km, lat, lon}
    where lat/lon is the storm center AT the pass (the b-deck, interpolated).

    Predicted from TLEs (sat_tcweb.predict_overpasses) rather than found by
    scanning granules: a day is ~900 granules per bird, and the geometry says
    in advance which three minutes of them can possibly hold the storm."""
    import sat_tcweb as T
    # On a fixed clock: the 30 s propagation steps start on a whole minute, so
    # the same pass comes back at the same instant on every run (its renders
    # are cached by that instant).
    now = (now or datetime.now(UTC)).replace(second=0, microsecond=0)
    track = storm_track(sid)
    if storm is None:
        try:
            storm = T.resolve_storm(sid)
        except Exception:                                    # noqa: BLE001
            storm = None
    fb = (storm["lat"], storm["lon"]) if storm else None
    here = center_at(track, now, fallback=fb)
    if here is None:
        return []
    if platforms is None:
        platforms = list(ATMS_PLATFORMS)
        if gpm_ready():
            import mw_gpm
            platforms += list(mw_gpm.PLATFORMS)
        if ascat_ready():
            import mw_ascat
            platforms += list(mw_ascat.PLATFORMS)
    # ASCAT rides MetOp: predict the MetOp, then hand the pass to each
    # instrument asked for (MHS via PPS, ASCAT via the Data Store).
    ascat_of = {}
    try:
        import mw_ascat
        ascat_of = {v[0]: k for k, v in mw_ascat.PLATFORMS.items()
                    if k in platforms}
    except ImportError:
        pass
    plats = sorted({p for p in platforms if not _is_ascat(p)} | set(ascat_of))
    # The storm moves over the window; predict against where it was halfway
    # and widen the swath test by how far it can have gone either side.
    mid = center_at(track, now - timedelta(hours=hours / 2), fallback=here)
    moved = _km(here[0], here[1], mid[0], mid[1])
    raw = T.predict_overpasses(mid[0], mid[1], horizon_h=hours, platforms=plats,
                               now=now - timedelta(hours=hours), step_s=30,
                               margin_km=margin_km + moved)
    out = []
    tles = T._load_tle_cache()
    for p in raw:
        t = p["closest"]
        if t > now - timedelta(minutes=8):
            continue              # not on the bucket yet (~6 min latency)
        lat, lon = center_at(track, t, fallback=here)
        # The prediction measured against the storm's MID-WINDOW position;
        # re-measure against where it was at the pass. A pass that could not
        # reach the core is dropped here rather than downloaded to find out.
        d = _pass_miss_km(T, tles, p["platform"], t, track, (lat, lon))
        dist = round(d, 1) if d is not None else p["min_dist_km"]
        uses = [x for x in ([p["platform"]] if p["platform"] in platforms
                            else []) + ([ascat_of[p["platform"]]]
                                        if p["platform"] in ascat_of else [])]
        for plat in uses:
            if _is_ascat(plat):
                import mw_ascat
                half = mw_ascat.SWATH_HALF_KM
            else:
                half = (T.PLATFORM_TLE.get(plat) or {}).get("swath_km", 1500) / 2
            if d is not None and d > half + margin_km:
                continue
            out.append(dict(platform=plat, closest=t, lat=lat, lon=lon,
                            min_dist_km=dist, label=platform_label(plat)))
    out.sort(key=lambda p: p["closest"], reverse=True)
    return out


def _pass_miss_km(T, tles, platform, t, track, fallback):
    """Closest the sub-satellite track came to the storm (at ITS position
    at each instant) within 4 minutes of `t`, in km -- or None when the
    platform's TLE is not to hand."""
    try:
        import ephem
        norad = (T.PLATFORM_TLE.get(platform) or {}).get("norad")
        tle = T._get_tle(norad, cache=tles) if norad else None
        if tle is None:
            return None
        body = ephem.readtle(*tle)
    except Exception:                                        # noqa: BLE001
        return None
    best = None
    for k in range(-24, 25):
        tt = t + timedelta(seconds=10 * k)
        body.compute(ephem.Date(tt))
        slat, slon = center_at(track, tt, fallback=fallback)
        d = _km(slat, slon, math.degrees(body.sublat),
                math.degrees(body.sublong))
        best = d if best is None or d < best else best
    return best


def _km(lat1, lon1, lat2, lon2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


# =============================================================================
#  ATMS granules (NOAA open data on AWS)
# =============================================================================
_FS = None
_FS_LOCK = threading.Lock()
_LISTINGS = {}        # (bucket, kind, yyyymmdd) -> (monotonic, {key: path})
_GRAN_RE = re.compile(r"_d(\d{8})_t(\d{6})\d_e(\d{6})\d_b\d+_c(\d+)_")


def _fs():
    global _FS
    with _FS_LOCK:
        if _FS is None:
            import s3fs
            _FS = s3fs.S3FileSystem(anon=True)
        return _FS


def _listing(bucket, kind, day):
    """{(start datetime): path} for one day's granules of `kind`
    (ATMS-SDR / ATMS-SDR-GEO). Newest reprocessing wins a duplicate. A past
    day is listed once; today's listing goes stale after 3 minutes."""
    key = (bucket, kind, day.strftime("%Y%m%d"))
    hit = _LISTINGS.get(key)
    today = day.date() == datetime.now(UTC).date()
    if hit and (not today or time.monotonic() - hit[0] < 180):
        return hit[1]
    try:
        names = _fs().ls(f"{bucket}/{kind}/{day:%Y/%m/%d}")
    except FileNotFoundError:
        names = []
    best = {}
    for n in names:
        m = _GRAN_RE.search(n)
        if not m:
            continue
        t = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").replace(tzinfo=UTC)
        if t not in best or m.group(4) > best[t][0]:
            best[t] = (m.group(4), n)
    out = {t: v[1] for t, v in best.items()}
    _LISTINGS[key] = (time.monotonic(), out)
    return out


def _granules(bucket, kind, t0, t1):
    days = {t0.date(), t1.date()}
    out = {}
    for d in sorted(days):
        day = datetime(d.year, d.month, d.day, tzinfo=UTC)
        for t, path in _listing(bucket, kind, day).items():
            # A granule is 32 s; keep any that overlaps the window.
            if t0 - timedelta(seconds=40) <= t <= t1:
                out[t] = path
    return out


def _cache_path(*parts):
    p = os.path.join(CACHE_DIR, *parts)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    return p


def _read_h5(path):
    """An S3 object's bytes, via the on-disk cache (granules never change)."""
    local = _cache_path("atms", os.path.basename(path))
    if os.path.isfile(local):
        with open(local, "rb") as fh:
            return fh.read()
    raw = _fs().cat(path)
    # Per-process: the gallery's build and the auto-build's can fetch the
    # same granule at the same moment.
    tmp = f"{local}.{os.getpid()}.part"
    with open(tmp, "wb") as fh:
        fh.write(raw)
    os.replace(tmp, local)
    return raw


class NotYet(Exception):
    """The pass's granules are not on the bucket yet. NOAA-20/21 land ~6 min
    after the scan; Suomi-NPP has been running ~50 min behind (2026-09-24)."""


def load_atms_pass(platform, t_closest, lat0, lon0, half_deg=7.0,
                   window_min=4.0, workers=8):
    """The ATMS fields of view inside a box around (lat0, lon0) for the pass
    whose closest approach is `t_closest`.

    Geolocation first (it is what says which granules actually cross the
    box), then brightness temperatures for only those. Returns
    {lat, lon, tb (N, 22) K, time, platform} or None when the pass missed."""
    import h5py
    bucket, _code, _label = ATMS_PLATFORMS[platform]
    t0 = t_closest - timedelta(minutes=window_min)
    t1 = t_closest + timedelta(minutes=window_min)
    geo = _granules(bucket, "ATMS-SDR-GEO", t0, t1)
    sdr = _granules(bucket, "ATMS-SDR", t0, t1)
    keys = sorted(set(geo) & set(sdr))
    if not keys:
        if datetime.now(UTC) - t_closest < timedelta(hours=6):
            raise NotYet(f"{platform} {t_closest:%H:%M}Z is not on "
                         f"{bucket} yet")
        return None
    pad = half_deg + 2.5

    def _geo(k):
        with h5py.File(io.BytesIO(_read_h5(geo[k])), "r") as h:
            g = h["All_Data/ATMS-SDR-GEO_All"]
            la, lo = g["Latitude"][:], g["Longitude"][:]
        dlon = ((lo - lon0 + 180.0) % 360.0) - 180.0
        inside = (np.abs(la - lat0) <= pad) & (np.abs(dlon) <= pad / max(0.2, math.cos(math.radians(lat0))))
        return k, la, lo, inside

    with ThreadPoolExecutor(max_workers=workers) as pool:
        geos = [g for g in pool.map(_geo, keys) if g[3].any()]
    if not geos:
        return None

    def _sdr(item):
        k, la, lo, inside = item
        with h5py.File(io.BytesIO(_read_h5(sdr[k])), "r") as h:
            g = h["All_Data/ATMS-SDR_All"]
            raw = g["BrightnessTemperature"][:]
            f = g["BrightnessTemperatureFactors"][:]
        if raw.shape[:2] != la.shape:
            return None
        tb = raw.astype(np.float32) * f[0] + f[1]
        tb[raw >= 65528] = np.nan               # JPSS fill values
        tb[(tb < 50) | (tb > 350)] = np.nan
        return la[inside], lo[inside], tb[inside]

    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = [p for p in pool.map(_sdr, geos) if p is not None]
    if not parts:
        return None
    lat = np.concatenate([p[0] for p in parts])
    lon = np.concatenate([p[1] for p in parts])
    tb = np.concatenate([p[2] for p in parts])
    ok = np.isfinite(lat) & np.isfinite(lon) & (np.abs(lat) <= 90)
    return dict(lat=lat[ok], lon=lon[ok], tb=tb[ok], platform=platform,
                sensor="ATMS", time=t_closest,
                start=min(g[0] for g in geos),
                end=max(g[0] for g in geos) + timedelta(seconds=32))


# =============================================================================
#  Gridding
# =============================================================================
def grid_box(lat0, lon0, half_deg=6.0, px=720):
    """A storm-centered lat/lon box: (lats[ny], lons[nx]) at ~equal km per
    pixel both ways (the longitude span widens with 1/cos(lat))."""
    coslat = max(0.2, math.cos(math.radians(lat0)))
    half_lon = half_deg / coslat
    ny = px
    nx = int(round(px * half_lon * coslat / half_deg))
    lats = np.linspace(lat0 + half_deg, lat0 - half_deg, ny)
    lons = np.linspace(lon0 - half_lon, lon0 + half_lon, nx)
    return lats, lons


def regrid(sw, values, lats, lons, max_gap_km=30.0):
    """Swath values (N,) at sw['lat'], sw['lon'] onto the (lats x lons) grid.

    Clough-Tocher (piecewise cubic, C1) interpolation over a Delaunay
    triangulation of the footprints -- what makes a 16 km swath read as a
    picture rather than a mosaic of dots. Plain linear left every sharp
    gradient (an eyewall at 165 GHz) drawn in visible triangle facets, and a
    Gaussian blend of the nearest footprints left the beam grid showing.
    The cubic's overshoot is clamped to the range actually observed. Every
    pixel farther than `max_gap_km` from a real footprint left
    empty, so the swath edge and any dropped scan stay honest. The limit
    grows with the footprints' own spacing: toward the scan edge they sit
    ~50 km apart, and a fixed limit cut a stripe down the middle of every
    gap between them."""
    from scipy.interpolate import CloughTocher2DInterpolator
    from scipy.spatial import cKDTree
    lat0 = float(np.mean(lats))
    lon0 = float(np.mean(lons))
    kx = 111.195 * math.cos(math.radians(lat0))
    ky = 111.195
    ok = np.isfinite(values)
    if ok.sum() < 3:
        return np.full((len(lats), len(lons)), np.nan, np.float32)
    dlon = ((sw["lon"][ok] - lon0 + 180.0) % 360.0) - 180.0
    x = dlon * kx
    y = (sw["lat"][ok] - lat0) * ky
    gx, gy = np.meshgrid((lons - lon0) * kx, (lats - lat0) * ky)
    pts = np.column_stack([x, y])
    v = values[ok].astype(np.float64)
    f = CloughTocher2DInterpolator(pts, v)
    out = np.clip(f(gx, gy), v.min(), v.max()).astype(np.float32)
    tree = cKDTree(pts)
    # Each footprint's spacing: the WIDEST of its eight nearest neighbors.
    # The nearest few are the along-track ones (~16 km, then ~32 km two scans
    # off) everywhere, while ACROSS the scan footprints spread to ~65 km at
    # the swath edge -- measured on the nearest four, the mask cut a seam
    # down every edge-of-swath pass. Eight reach the cross-track neighbor.
    nn, _j = tree.query(pts, k=9)
    spacing = 0.6 * np.nanmax(np.where(np.isinf(nn[:, 1:]), np.nan,
                                        nn[:, 1:]), axis=1)
    d, i = tree.query(np.column_stack([gx.ravel(), gy.ravel()]),
                      distance_upper_bound=4.0 * max_gap_km)
    far = np.isinf(d)
    lim = np.full(d.shape, max_gap_km)
    lim[~far] = np.maximum(max_gap_km, 1.1 * spacing[i[~far]])
    out[(far | (d > lim)).reshape(out.shape)] = np.nan
    return out


def coverage(grid, radius_px=None):
    """Fraction of the storm's core (a disc a sixth of the box across,
    centered) that holds data -- how much of THE STORM a pass saw, which is
    what a reader asks of an edge-of-swath pass."""
    ny, nx = grid.shape[:2]
    r = radius_px or min(ny, nx) / 6.0
    yy, xx = np.ogrid[:ny, :nx]
    disc = (yy - ny / 2.0) ** 2 + (xx - nx / 2.0) ** 2 <= r * r
    ok = grid[..., 3] > 0 if grid.ndim == 3 else np.isfinite(grid)
    return float(ok[disc].mean())


# =============================================================================
#  Products from a pass
# =============================================================================
def atms_field(sw, product):
    """The (N,) swath values for `product` from an ATMS pass, or None when
    ATMS has no version of it (the PCTs and color composites need a V/H pair
    ATMS does not have)."""
    meta = PRODUCTS.get(product) or {}
    ch = meta.get("atms")
    if not ch:
        return None
    return sw["tb"][:, ATMS_CHANNELS[ch][0] - 1]


def _is_gpm(sw):
    return "bands" in sw


def ascat_ready():
    """Is the EUMETSAT key set up (so ASCAT winds can be fetched)?"""
    try:
        import mw_ascat
        return mw_ascat.available()
    except Exception:                                        # noqa: BLE001
        return False


def _is_ascat(platform):
    return str(platform).startswith("ascat-")


def gpm_ready():
    """Is NASA PPS set up (so the conical imagers can be fetched)?"""
    try:
        import mw_gpm
        return mw_gpm.available()
    except Exception:                                        # noqa: BLE001
        return False


def platform_label(platform):
    if platform in ATMS_PLATFORMS:
        return ATMS_PLATFORMS[platform][2]
    if _is_ascat(platform):
        import mw_ascat
        return mw_ascat.PLATFORMS[platform][2]
    try:
        import mw_gpm
        return mw_gpm.PLATFORMS[platform][2]
    except (ImportError, KeyError):
        return str(platform)


def sensor_of(platform):
    if platform in ATMS_PLATFORMS:
        return "ATMS"
    if _is_ascat(platform):
        return "ASCAT"
    try:
        import mw_gpm
        s = mw_gpm.PLATFORMS[platform][0]
        return mw_gpm.SENSOR_NAME.get(s, s)
    except (ImportError, KeyError):
        return ""


def can_make(platform, product):
    if platform in ATMS_PLATFORMS:
        return bool((PRODUCTS.get(product) or {}).get("atms"))
    if _is_ascat(platform):
        return product == "ascat"
    if product == "ascat":
        return False
    try:
        import mw_gpm
        return product in mw_gpm.makes(mw_gpm.PLATFORMS[platform][0])
    except (ImportError, KeyError):
        return False


def load_pass(p, half_deg=7.0):
    """The pass `p` (from find_passes) from whichever source flies it.
    Raises NotYet when a recent pass's files have not landed."""
    if p["platform"] in ATMS_PLATFORMS:
        return load_atms_pass(p["platform"], p["closest"], p["lat"], p["lon"],
                              half_deg=half_deg)
    if _is_ascat(p["platform"]):
        import mw_ascat
        sw = mw_ascat.load_pass(p["platform"], p["closest"], p["lat"],
                                p["lon"], half_deg=half_deg)
        if sw is None and datetime.now(UTC) - p["closest"] < timedelta(
                hours=mw_ascat.not_yet_hours()):
            raise NotYet(f"{p['platform']} {p['closest']:%H:%M}Z winds are "
                         f"not posted yet")
        return sw
    import mw_gpm
    sw = mw_gpm.load_pass(p["platform"], p["closest"], p["lat"], p["lon"],
                          half_deg=half_deg)
    if sw is None and datetime.now(UTC) - p["closest"] < timedelta(hours=6):
        # NRT 1C files lag the pass by an hour or more (whole orbits for
        # AMSR3 and SSMIS): not there yet is not a miss.
        raise NotYet(f"{p['platform']} {p['closest']:%H:%M}Z is not on PPS yet")
    return sw


def product_grid(sw, product, lats, lons):
    """`product` from this pass on the grid: (ny, nx) K, (ny, nx, 4) RGBA for
    a color composite, or None when this sensor does not make it. ASCAT's
    is its wind speed in knots."""
    if "winds" in sw:
        if product != "ascat":
            return None
        w = sw["winds"]
        gap = 20.0 if sw.get("resolution_km", 12.5) <= 13 else 45.0
        return regrid(w, w["speed"] * 1.943844, lats, lons, gap)
    if product == "ascat":
        return None
    if _is_gpm(sw):
        import mw_gpm
        return mw_gpm.gridded(sw, product, lats, lons, regrid)
    vals = atms_field(sw, product)
    if vals is None:
        return None
    return regrid(sw, vals, lats, lons, max_gap_km(sw, product))


def has_data(field):
    if field is None:
        return False
    if field.ndim == 3:
        return bool((field[..., 3] > 0).any())
    return bool(np.isfinite(field).any())


def product_label(sw, product):
    """The product as this sensor makes it: SSMIS's '89' is its 91 GHz."""
    if "winds" in sw:
        return PRODUCTS[product]["label"]
    if _is_gpm(sw):
        import mw_gpm
        single = mw_gpm.SINGLES.get(sw.get("pps_sensor", sw["sensor"]), {})
        band = mw_gpm.PRODUCT_BAND.get(product)
        if product in single and (band is None or band not in sw["bands"]):
            return single[product][2]
        base = mw_gpm.BAND_LABEL[sw["sensor"]][band]
        tail = {"pct": " PCT", "color": " color"}
        for k, t in tail.items():
            if k in product:
                return base + t
        return base + (" H" if product.endswith("H") else " V")
    return PRODUCTS[product]["label"]


def channel_label(sw, product):
    if "winds" in sw:
        return "ASCAT 10 m wind"
    if _is_gpm(sw):
        return product_label(sw, product)
    meta = PRODUCTS[product]
    return ATMS_CHANNELS.get(meta.get("atms") or "", (None, meta["label"]))[1]


def atms_products():
    return [p for p, m in PRODUCTS.items() if m.get("atms")]


def max_gap_km(sw, product):
    """Largest hole the regrid may bridge: ATMS 88-183 GHz footprints are
    ~16 km at nadir and ~50 km along the scan edge, 23/31 GHz ~74 km."""
    ch = (PRODUCTS.get(product) or {}).get("atms")
    if ch in ("23", "31"):
        return 60.0
    return 32.0


# =============================================================================
#  Rendering -- FrostByte's two looks
# =============================================================================
# Laid out like tropical/meso_wpac.py's storm floater, the family's other
# storm-centered PlateCarree product: a square map, the colorbar hung off its
# right edge, and the header in whichever look the process was asked for --
# the broadcast plate (sat._frost_title_header: banner, emblem, byline, data
# bar, watermark) or, under FB_LITE=1, the minimal one-row header with the
# house credit flush right (fb_banner.draw_lite_banner).
def _lite():
    try:
        import fb_banner
        return bool(fb_banner.lite())
    except Exception:                                        # noqa: BLE001
        return False


def set_look(look):
    """'minimal' or 'broadcast' for the rest of this process. fb_banner reads
    FB_LITE once, at import, so a module already loaded is told directly."""
    lite = look == "minimal"
    os.environ["FB_LITE"] = "1" if lite else "0"
    fbb = sys.modules.get("fb_banner")
    if fbb is not None:
        fbb.LITE = lite


SOURCES = {
    "ATMS": "NOAA/NESDIS JPSS · NOAA Open Data",
    "GMI": "NASA/JAXA GPM · NASA PPS",
    "AMSR3": "JAXA GOSAT-GW · NASA PPS",
    "MWI": "USSF WSF-M · NASA PPS",
    "AMSR2": "JAXA GCOM-W1 · NASA PPS",
    "MHS": "EUMETSAT MetOp · NASA PPS",
    "ASCAT": "EUMETSAT OSI SAF / KNMI",
    "SSMIS": "DMSP · NASA PPS",
}


def pass_title(storm_name, sid, platform_label, sensor, product, when,
               underlay="", label=None, source=None):
    """(title_top, title_bottom) for one pass: what and where in white, when
    and from what in the blue row -- including the IR scan under it."""
    meta = PRODUCTS[product]
    who = f"{storm_name} ({sid.upper()})" if storm_name else sid.upper()
    top = f"{who} — {platform_label} {sensor} · {label or meta['label']}"
    bottom = (f"{when:%Y-%m-%d %H:%M} UTC pass · "
              f"{source or SOURCES.get(sensor, sensor)}")
    if underlay:
        bottom += f" · under it: {underlay}"
    return top, bottom


def ir_underlay(lats, lons, t):
    """(field K, label) of the geostationary clean IR nearest `t` on the
    pass's grid, or (None, '') -- never fatal: a pass draws without it."""
    try:
        import mw_ir
        return mw_ir.ir_on_grid(lats, lons, t)
    except Exception as e:                                   # noqa: BLE001
        _dbg(f"IR underlay skipped ({type(e).__name__}: {e})")
        return None, ""


def render_pass(sw, product, out_path, sid, storm_name="", lat0=None,
                lon0=None, half_deg=6.0, dpi=140, grid=None, underlay=None):
    """Draw one pass of one product to `out_path`. Returns a dict describing
    it ({png, coverage, coldest, ...}) or None when the product has no data
    in the box. `grid` = (lats, lons, field) to reuse an earlier regrid;
    `underlay` = (ir field, label) to reuse an earlier IR fetch, False for
    none, None to fetch it here."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.patheffects as pe
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    lite = _lite()
    meta = PRODUCTS[product]
    if grid is None:
        lats, lons = grid_box(lat0, lon0, half_deg)
        field = product_grid(sw, product, lats, lons)
    else:
        lats, lons, field = grid
    if not has_data(field):
        return None
    rgb = field.ndim == 3
    cov = coverage(field)
    try:
        from sat import (_frost_title_header, _style_map_frame, GLASS_ACCENT,
                         GLASS_FILL, TEXT_OUTLINE)
    except Exception:                                        # noqa: BLE001
        _frost_title_header = None
        GLASS_ACCENT, GLASS_FILL = "#00BFFF", "#222A35"
        TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground="black"),
                        pe.Normal()]

        def _style_map_frame(ax, color=GLASS_ACCENT, lw=2.0):
            try:
                ax.spines["geo"].set_edgecolor(color)
                ax.spines["geo"].set_linewidth(lw)
            except Exception:                                # noqa: BLE001
                pass

    winds = sw.get("winds") if product == "ascat" else None
    if winds is not None:
        cmap, wnorm = wind_colormap()
        vmin = vmax = None
    else:
        cmap, vmin, vmax = (None, None, None) if rgb else colormap(meta["kind"])
        wnorm = None
    fig = plt.figure(figsize=(11.5, 11.5), facecolor="#262626")
    # The plate's map is a touch narrower than meso_wpac's so the colorbar's
    # label clears the right edge (the channel names here are long).
    ax = fig.add_axes([0.045, 0.045, 0.875, 0.875] if lite
                      else [0.055, 0.045, 0.86, 0.855],
                      projection=ccrs.PlateCarree())
    extent = [float(lons[0]), float(lons[-1]), float(lats[-1]), float(lats[0])]
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    ax.set_facecolor("#0E151D")
    if underlay is None:
        underlay = ir_underlay(lats, lons, sw["time"])
    ir, ir_label = underlay if underlay else (None, "")
    if ir is not None:
        import mw_ir
        icmap, ilo, ihi = mw_ir.gray_ir_cmap()
        ax.imshow(np.ma.masked_invalid(ir), cmap=icmap, vmin=ilo, vmax=ihi,
                  extent=extent, origin="upper", transform=ccrs.PlateCarree(),
                  interpolation="bilinear", zorder=1.2)
    if rgb:
        im = ax.imshow(field, extent=extent, origin="upper",
                       transform=ccrs.PlateCarree(), interpolation="bilinear",
                       zorder=1.5)
    else:
        im = ax.imshow(np.ma.masked_invalid(field), cmap=cmap, vmin=vmin,
                       vmax=vmax, norm=wnorm, extent=extent, origin="upper",
                       transform=ccrs.PlateCarree(),
                       interpolation="nearest" if wnorm is not None
                       else "bilinear",
                       alpha=0.82 if wnorm is not None else None, zorder=1.5)
    if winds is not None:
        _draw_barbs(ax, winds, extent, ccrs, pe)
    ax.add_feature(cfeature.COASTLINE.with_scale("10m"),
                   edgecolor="#0A141D", linewidth=2.6, zorder=2.9)
    ax.add_feature(cfeature.COASTLINE.with_scale("10m"),
                   edgecolor=GLASS_ACCENT, linewidth=1.2, zorder=3.0)
    ax.add_feature(cfeature.BORDERS.with_scale("10m"), edgecolor=GLASS_ACCENT,
                   linewidth=0.8, linestyle=":", alpha=0.9, zorder=3.02)
    step = 2 if half_deg <= 8 else 5
    gl = ax.gridlines(draw_labels=True, linestyle="--", linewidth=0.7,
                      color="#7B7FD4", alpha=0.7, zorder=3.4,
                      xlocs=np.arange(-180, 181, step),
                      ylocs=np.arange(-90, 91, step))
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {"size": 11, "color": "white", "path_effects": TEXT_OUTLINE}
    gl.ylabel_style = {"size": 11, "color": "white", "path_effects": TEXT_OUTLINE}
    try:
        from tropical_wpac import draw_geo_labels
        draw_geo_labels(ax, fence=False)
    except Exception:                                        # noqa: BLE001
        pass
    coldest = float("nan") if (rgb or winds is not None) \
        else float(np.nanmin(field))
    if rgb:
        stat = f"storm core {cov * 100:.0f}% in the swath"
        ax.text(0.5, 0.985, RGB_KEY[product], transform=ax.transAxes,
                color="white", fontsize=9.5, fontweight="bold", ha="center",
                va="top", zorder=6.6,
                bbox=dict(boxstyle="round,pad=0.35", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, lw=1.2, alpha=0.88))
    elif winds is not None:
        good = ~winds["bad"]
        peak = float(np.nanmax(winds["speed"][good])) * 1.943844 \
            if good.any() else float("nan")
        stat = (f"max wind {peak:.0f} kt (QC-passed cells)  ·  storm core "
                f"{cov * 100:.0f}% in the swath")
        ax.text(0.5, 0.985, "barbs: ASCAT 10 m wind (kt)  ·  gray barbs: "
                "failed KNMI quality control (often heavy rain)",
                transform=ax.transAxes, color="white", fontsize=9.5,
                fontweight="bold", ha="center", va="top", zorder=6.6,
                bbox=dict(boxstyle="round,pad=0.35", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, lw=1.2, alpha=0.88))
    else:
        stat = (f"coldest {coldest:.0f} K"
                if meta["kind"] in ("ice", "ice165", "wv")
                else f"warmest {float(np.nanmax(field)):.0f} K")
        stat += f"  ·  storm core {cov * 100:.0f}% in the swath"
    # Bottom RIGHT: the plate's watermark and data bar take the bottom left.
    ax.text(0.988, 0.014, stat, transform=ax.transAxes, color=GLASS_ACCENT,
            fontsize=10, fontweight="bold", ha="right", va="bottom", zorder=6.6,
            path_effects=[pe.withStroke(linewidth=1.6, foreground="black"),
                          pe.Normal()])
    try:
        fig.canvas.draw()
    except Exception:                                        # noqa: BLE001
        pass
    if not rgb:
        mp = ax.get_position()
        cax = fig.add_axes([mp.x1 + 0.012, mp.y0, 0.018, mp.height])
        ticks = WIND_KT_BREAKS if winds is not None \
            else colortable_ticks(meta["kind"])
        cb = fig.colorbar(im, cax=cax, ticks=ticks)
        cb.set_label(f"{channel_label(sw, product)} (kt)" if winds is not None
                     else f"{channel_label(sw, product)} brightness temp (K)",
                     color=GLASS_ACCENT, weight="bold",
                     path_effects=TEXT_OUTLINE)
        cb.ax.tick_params(labelcolor="white", labelsize=9)
        try:
            cb.outline.set_edgecolor(GLASS_ACCENT)
            cb.outline.set_linewidth(2.0)
        except Exception:                                    # noqa: BLE001
            pass
    _style_map_frame(ax)
    plabel = platform_label(sw["platform"])
    top, bottom = pass_title(storm_name, sid, plabel, sw.get("sensor", ""),
                             product, sw["time"],
                             underlay=ir_label if ir is not None else "",
                             label=product_label(sw, product),
                             source=sw.get("source_label"))
    if lite:
        import fb_banner
        pos = ax.get_position()
        fb_banner.draw_lite_banner(fig, top, bottom, pos.x0, pos.x1,
                                   brand=fb_banner.LITE_BRAND)
    elif _frost_title_header is not None:
        _frost_title_header(ax, top, bottom)
    if not lite:
        try:
            from fb_watermark import draw_dynamic_background
            draw_dynamic_background(fig, panels=None)
        except Exception:                                    # noqa: BLE001
            pass
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    root, ext = os.path.splitext(out_path)
    # Per-process (two builds can draw the same pass at once), and ending in
    # the real extension, which savefig picks the format by.
    tmp = f"{root}.part{os.getpid()}{ext or '.png'}"
    fig.savefig(tmp, dpi=dpi, facecolor=fig.get_facecolor())
    plt.close(fig)
    os.replace(tmp, out_path)
    return dict(png=out_path, product=product, platform=sw["platform"],
                platform_label=plabel, sensor=sw.get("sensor", ""),
                time=sw["time"].strftime("%Y-%m-%dT%H:%M:%S"),
                coverage=round(cov, 3),
                coldest=None if (rgb or winds is not None)
                else round(coldest, 1),
                look="minimal" if lite else "broadcast",
                underlay=ir_label if ir is not None else "",
                source=sw.get("source", ""))


def _draw_barbs(ax, winds, extent, ccrs, pe):
    """ASCAT's vectors as barbs in knots, thinned to one per ~40 km: white
    where the cell passed quality control, gray where KNMI's QC failed it
    (often the rain in the core -- shown, not hidden)."""
    import mw_ascat
    lon0 = (extent[0] + extent[1]) / 2.0
    lon = ((winds["lon"] - lon0 + 180.0) % 360.0) - 180.0 + lon0
    lat = winds["lat"]
    ok = (lon >= extent[0]) & (lon <= extent[1]) \
        & (lat >= extent[2]) & (lat <= extent[3])
    if not ok.any():
        return
    idx = np.where(ok)[0]
    idx = idx[mw_ascat.thin(lat[idx], lon[idx], 40.0)]
    u, v = mw_ascat.uv_knots(winds["speed"][idx], winds["dir"][idx])
    bad = winds["bad"][idx]
    for sel, color, z in ((~bad, "white", 4.2), (bad, "#8A93A6", 4.1)):
        if sel.any():
            ax.barbs(lon[idx][sel], lat[idx][sel], u[sel], v[sel],
                     length=5.2, color=color, linewidth=0.75,
                     path_effects=[pe.withStroke(linewidth=1.8,
                                                 foreground="black")],
                     transform=ccrs.PlateCarree(), zorder=z)


# =============================================================================
#  Building a storm's pass page
# =============================================================================
# Renders live under the cache, by storm / look / product, one PNG per pass
# plus a sidecar .json describing it. A pass is immutable once the granules
# are on the bucket, so a render is made once and served from disk after.
MIN_CORE_COVERAGE = 0.05       # a pass that saw less of the storm is skipped


def render_dir(sid, look, product):
    return os.path.join(CACHE_DIR, "renders", sid.lower(), look, product)


def _look_now():
    return "minimal" if _lite() else "broadcast"


def _pass_stem(p):
    return f"{p['platform']}_{p['closest']:%Y%m%d_%H%M}"


def _cached_render(folder, p, tol_min=5):
    """(png, meta) of an earlier render of pass `p` in `folder`, matched by
    platform and time within `tol_min` -- a refreshed TLE can move a
    predicted closest approach by a propagation step. None when none."""
    try:
        names = os.listdir(folder)
    except OSError:
        return None
    for n in names:
        if not (n.startswith(p["platform"] + "_") and n.endswith(".json")):
            continue
        try:
            t = datetime.strptime(n[len(p["platform"]) + 1:-5],
                                  "%Y%m%d_%H%M").replace(tzinfo=UTC)
        except ValueError:
            continue
        if abs((t - p["closest"]).total_seconds()) <= tol_min * 60:
            png = os.path.join(folder, n[:-5] + ".png")
            if os.path.isfile(png):
                return png, os.path.join(folder, n)
    return None


def _emit(kind, obj):
    """One machine-readable progress line for whoever is reading stdout (the
    Satellite page's pass gallery)."""
    print(f"{kind} {json.dumps(obj, default=str)}", flush=True)


def build(sid, products, hours=36, max_passes=18, half_deg=6.0,
          platforms=None, stop=None):
    """Render every recent ATMS pass over the storm for each product, newest
    first, reusing anything already on disk. Prints:

      MWPLAN [ {platform, time, label} ... ]     the passes it will try
      MWPASS {png, product, platform, time, coverage, ...}   each one done
      MWSKIP {platform, time, why}               a pass that had nothing
      MWDONE {n}

    Returns the list of MWPASS dicts."""
    sid = sid.lower()
    look = _look_now()
    name = storm_name(sid)
    products = [p for p in products if p in PRODUCTS]
    passes = [p for p in find_passes(sid, hours=hours, platforms=platforms)
              if any(can_make(p["platform"], x) for x in products)]
    passes = passes[:max_passes]
    if not passes and products and not any(
            (PRODUCTS[x] or {}).get("atms") for x in products) \
            and not gpm_ready():
        why = ("the PCTs and color composites come from GMI, AMSR3, MWI and "
               "SSMIS -- add a NASA PPS registration in Settings > Keys & AI")
        _emit("MWPLAN", [])
        _emit("MWDONE", {"n": 0, "why": why})
        return []
    _emit("MWPLAN", [{"platform": p["platform"], "label": p["label"],
                      "sensor": sensor_of(p["platform"]),
                      "time": p["closest"].strftime("%Y-%m-%dT%H:%M:%S"),
                      "dist_km": p["min_dist_km"]} for p in passes])
    done = []
    for p in passes:
        if stop is not None and stop():
            break
        stem = _pass_stem(p)
        plan_t = p["closest"].strftime("%Y-%m-%dT%H:%M:%S")
        # Misses are remembered PER PRODUCT: a pass can have one product and
        # not another (DMSP F17's 37 GHz V channel is dead; its 91 GHz is
        # fine), and a pass-wide marker once wrote off the good ones too.
        def _miss(prod):
            return os.path.join(CACHE_DIR, "renders", sid, f"{stem}.{prod}.miss")
        wanted = [x for x in products if can_make(p["platform"], x)]
        live = [x for x in wanted if not os.path.isfile(_miss(x))]
        if wanted and not live:
            _emit("MWSKIP", {"platform": p["platform"], "time": plan_t,
                             "why": "cached miss"})
            continue
        todo, have = [], []
        for prod in live:
            png = os.path.join(render_dir(sid, look, prod), stem + ".png")
            meta = png[:-4] + ".json"
            hit = _cached_render(render_dir(sid, look, prod), p)
            if hit is not None:
                try:
                    with open(hit[1]) as fh:
                        have.append(json.load(fh))
                    continue
                except (OSError, ValueError):
                    pass
            todo.append((prod, png, meta))
        for m in have:
            m["plan_time"] = plan_t
            _emit("MWPASS", m)
            done.append(m)
        if not todo:
            continue
        when = plan_t = p["closest"].strftime("%Y-%m-%dT%H:%M:%S")
        try:
            sw = load_pass(p, half_deg=half_deg + 1.0)
        except NotYet:
            _emit("MWSKIP", {"platform": p["platform"], "time": when,
                             "why": "not posted yet", "later": True})
            continue
        except Exception as e:                               # noqa: BLE001
            _emit("MWSKIP", {"platform": p["platform"], "time": when,
                             "why": f"{type(e).__name__}: {e}"})
            continue
        if sw is None:
            for x in live:
                _mark_miss(_miss(x), "no granules crossed the box", p["closest"])
            _emit("MWSKIP", {"platform": p["platform"], "time": when,
                             "why": "no granules crossed the box"})
            continue
        lats, lons = grid_box(p["lat"], p["lon"], half_deg)
        under = ir_underlay(lats, lons, sw["time"])
        drew = False
        for prod, png, meta in todo:
            field = product_grid(sw, prod, lats, lons)
            if field is None:
                continue                    # this sensor does not make it
            if not has_data(field) or coverage(field) < MIN_CORE_COVERAGE:
                _mark_miss(_miss(prod), "no data over the storm", p["closest"])
                continue
            info = render_pass(sw, prod, png, sid, name, p["lat"], p["lon"],
                               half_deg, grid=(lats, lons, field),
                               underlay=under)
            if info is None:
                continue
            info.update(sid=sid, storm=name, lat=p["lat"], lon=p["lon"],
                        dist_km=p["min_dist_km"])
            with open(meta, "w") as fh:
                json.dump(info, fh)
            info["plan_time"] = plan_t
            _emit("MWPASS", info)
            done.append(info)
            drew = True
        if not drew and not have:
            _emit("MWSKIP", {"platform": p["platform"], "time": when,
                             "why": "the swath missed the storm"})
    _emit("MWDONE", {"n": len(done)})
    prune_cache()
    return done


# How long each part of the cache is worth keeping. Granules are only needed
# until the pass is drawn (~300 MB a day across three birds if kept); the
# IR underlays are only reused by a re-render; the renders are what the
# gallery shows, and a pass older than a few days is history, not a product.
KEEP_DAYS = {"atms": 2.0, "gpm": 2.0, "ir": 4.0, "renders": 6.0}


def prune_cache(now=None, every_s=3600):
    """Drop cache files past their KEEP_DAYS. At most once an hour (a stamp
    file says when it last ran), so a build that runs every few minutes does
    not walk the tree every time."""
    now = time.time() if now is None else now
    stamp = os.path.join(CACHE_DIR, ".pruned")
    try:
        if now - os.path.getmtime(stamp) < every_s:
            return 0
    except OSError:
        pass
    gone = 0
    for part, days in KEEP_DAYS.items():
        top = os.path.join(CACHE_DIR, part)
        for d, _subs, files in os.walk(top, topdown=False):
            for f in files:
                path = os.path.join(d, f)
                try:
                    if now - os.path.getmtime(path) > days * 86400:
                        os.remove(path)
                        gone += 1
                except OSError:
                    pass
            if d != top:
                try:
                    os.rmdir(d)               # only succeeds when now empty
                except OSError:
                    pass
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with open(stamp, "w") as fh:
            fh.write(str(gone))
        os.utime(stamp, (now, now))
    except OSError:
        pass
    return gone


def _mark_miss(path, why, t_pass):
    """Remember that a pass had nothing, so the next build does not fetch it
    again -- but only once it is old enough that its granules are surely all
    on the bucket (a late one would otherwise be written off for good)."""
    if datetime.now(UTC) - t_pass < timedelta(hours=3):
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(why)
    except OSError:
        pass


def _landed(p):
    """Are pass `p`'s files posted? Listings only, nothing downloaded."""
    t = p["closest"]
    if _is_ascat(p["platform"]):
        try:
            import mw_ascat
            return mw_ascat.landed(p["platform"], t)
        except Exception:                                    # noqa: BLE001
            return False
    if p["platform"] in ATMS_PLATFORMS:
        bucket = ATMS_PLATFORMS[p["platform"]][0]
        return bool(_granules(bucket, "ATMS-SDR", t - timedelta(minutes=2),
                              t + timedelta(minutes=2)))
    try:
        import mw_gpm
        return bool(mw_gpm.files_for_pass(p["platform"], t))
    except Exception:                                        # noqa: BLE001
        return False


def drawn_latest(sid, products=None):
    """{product: {time, label, sensor}} of the newest pass FrostByte has
    actually DRAWN for each product (any look) -- what the gallery shows. A
    directory listing and one small JSON read per product."""
    base = os.path.join(CACHE_DIR, "renders", sid.lower())
    out = {}
    for look in ("minimal", "broadcast"):
        for prod in (products or PRODUCTS):
            folder = os.path.join(base, look, prod)
            try:
                metas = [n for n in os.listdir(folder) if n.endswith(".json")]
            except OSError:
                continue
            for n in metas:
                try:
                    with open(os.path.join(folder, n)) as fh:
                        m = json.load(fh)
                except (OSError, ValueError):
                    continue
                t = str(m.get("time") or "")
                if t and (prod not in out or t > out[prod]["time"]):
                    out[prod] = {"time": t, "platform": m.get("platform", ""),
                                 "label": m.get("platform_label", ""),
                                 "sensor": m.get("sensor", ""), "drawn": True}
    return out


def availability(sid, hours=36, products=None):
    """The newest LANDED pass per product over the storm: {product: {time,
    platform, label, sensor}}. The Satellite page's stoplight dots.

    Predicted passes, newest first, kept when the storm sat inside the
    sensor's swath and the pass's files are posted (file listings only -- no
    downloads), minus a product a pass is already known to lack (the
    per-product miss markers: DMSP F17 has no 37 GHz V)."""
    import sat_tcweb as T
    sid = sid.lower()
    products = [x for x in (products or PRODUCTS) if x in PRODUCTS]
    out = {}
    for p in find_passes(sid, hours=hours):
        todo = [x for x in products
                if x not in out and can_make(p["platform"], x)]
        if not todo:
            continue
        if _is_ascat(p["platform"]):
            import mw_ascat
            half = mw_ascat.SWATH_HALF_KM
        else:
            half = (T.PLATFORM_TLE.get(p["platform"]) or {}).get("swath_km", 1500) / 2
        if p["min_dist_km"] > half or not _landed(p):
            continue
        stem = _pass_stem(p)
        for x in todo:
            if os.path.isfile(os.path.join(CACHE_DIR, "renders", sid,
                                           f"{stem}.{x}.miss")):
                continue
            out[x] = {"time": p["closest"].strftime("%Y-%m-%dT%H:%M:%S"),
                      "platform": p["platform"], "label": p["label"],
                      "sensor": sensor_of(p["platform"])}
        if len(out) == len(products):
            break
    return out


def render_latest(sid, product, out_path, hours=36, min_core=0.5,
                  half_deg=6.0):
    """The newest pass that saw at least `min_core` of the storm's core (or
    the newest with anything, failing that), drawn to `out_path`. For
    Generate. Returns the info dict, or None."""
    sid = sid.lower()
    if product not in PRODUCTS:
        print(f"SCRIPT FAILED: unknown microwave product '{product}'.")
        return None
    if not (PRODUCTS[product] or {}).get("atms") and not gpm_ready():
        print(f"SCRIPT FAILED: '{product}' comes from GMI, AMSR3, MWI and SSMIS "
              f"(ATMS has no V/H pair) -- add a NASA PPS registration in "
              f"Settings > Keys & AI.")
        return None
    name = storm_name(sid)
    fallback = None
    for p in find_passes(sid, hours=hours):
        if not can_make(p["platform"], product):
            continue
        try:
            sw = load_pass(p, half_deg=half_deg + 1.0)
        except NotYet:
            continue
        if sw is None:
            continue
        lats, lons = grid_box(p["lat"], p["lon"], half_deg)
        field = product_grid(sw, product, lats, lons)
        cov = coverage(field) if has_data(field) else 0.0
        if cov >= min_core:
            return render_pass(sw, product, out_path, sid, name, p["lat"],
                               p["lon"], half_deg, grid=(lats, lons, field))
        if cov >= MIN_CORE_COVERAGE and fallback is None:
            fallback = (sw, p, (lats, lons, field))
    if fallback is not None:
        sw, p, grid = fallback
        return render_pass(sw, product, out_path, sid, name, p["lat"],
                           p["lon"], half_deg, grid=grid)
    print(f"SCRIPT FAILED: no ATMS pass over {sid.upper()} in the last "
          f"{hours} h saw the storm.")
    return None


# =============================================================================
#  CLI
# =============================================================================
def _main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="FrostByte's own passive-microwave imagery (ATMS, NOAA "
                    "open data) -- storm-centered passes in the house looks.")
    ap.add_argument("cmd", choices=("passes", "build", "render", "products",
                                    "availability"))
    ap.add_argument("--storm", help="storm id, e.g. EP172026")
    ap.add_argument("--product", default="89",
                    help="product (or comma list for build): " + ", ".join(atms_products()))
    ap.add_argument("--hours", type=float, default=36.0)
    ap.add_argument("--max-passes", type=int, default=18)
    ap.add_argument("--half-deg", type=float, default=6.0,
                    help="box half-width in degrees latitude (default 6)")
    ap.add_argument("--out", help="output PNG (render)")
    ap.add_argument("--nice", type=int, default=0,
                    help="lower this process's priority by N (the app's "
                         "gallery asks for 10: a background build)")
    ap.add_argument("--look", choices=("minimal", "broadcast"),
                    help="minimal = FB_LITE; broadcast = the plate "
                         "(default: whatever FB_LITE says)")
    a = ap.parse_args(argv)
    if a.nice and hasattr(os, "nice"):
        try:
            os.nice(a.nice)
        except OSError:
            pass
    if a.look:
        set_look(a.look)
    if a.cmd == "products":
        for k, m in PRODUCTS.items():
            src = f"ATMS {ATMS_CHANNELS[m['atms']][1]}" if m.get("atms") \
                else "GPM 1C imagers only"
            print(f"{k:8s} {m['label']:14s} [{src}]  {m['desc']}")
        return 0
    if not a.storm:
        ap.error("--storm is required")
    a.storm = resolve_sid(a.storm)
    if not a.storm:
        return 1
    if a.cmd == "passes":
        for p in find_passes(a.storm, hours=a.hours):
            print(f"{p['closest']:%Y-%m-%d %H:%M}Z  {p['label']:10s} "
                  f"{p['min_dist_km']:7.0f} km from track   "
                  f"storm at {p['lat']:.1f}, {p['lon']:.1f}")
        return 0
    if a.cmd == "availability":
        _emit("MWAVAIL", availability(a.storm, hours=a.hours))
        return 0
    if a.cmd == "build":
        out = build(a.storm, [x.strip() for x in a.product.split(",")],
                    hours=a.hours, max_passes=a.max_passes, half_deg=a.half_deg)
        return 0 if out else 10
    if a.cmd == "render":
        if not a.out:
            ap.error("--out is required for render")
        info = render_latest(a.storm, a.product, a.out, hours=a.hours,
                             half_deg=a.half_deg)
        if info is None:
            return 1
        print(f"✅ Saved: {info['png']}")
        return 0
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    sys.exit(_main())
