"""FrostByte — deep-layer (200–850 hPa) shear FORECAST for one storm.

The forward half of tc_diagnostics' shear trend. The trend reads the GFS
ANALYSIS at every past best-track fix; this reads the models' FORECASTS along
the official forecast track, so the question "is the shear coming or going?"
has an answer on one chart:

  * SHIPS        NHC's own statistical-dynamical guidance posts the shear it
                 fed its intensity forecast (the "SHEAR (KT)" / "SHEAR DIR"
                 rows of ftp.nhc.noaa.gov/atcf/stext/<cycle><id>_ships.txt).
                 GFS-based, along the interpolated official track. AL/EP/CP
                 only -- NHC does not run it for the other basins.
  * GFS          0.25° u/v at 200 and 850 hPa, one NOMADS grib-filter box per
                 lead around the track point.
  * ECMWF IFS    ECMWF open data (CC-BY-4.0) through fb_ecmwf_open: the cloud
  * ECMWF AIFS   mirrors first, every message kept 48 h, so the second product
                 that wants the same step pays nothing.

The three model lines are computed HERE the same way the trend computes its
history (200–850 hPa vector difference, averaged over the 180–420 nmi
annulus -- about CIMSS's 200–800 km), so the models differ only in their
forecasts. SHIPS uses its own averaging and is labeled as NHC's.

Every model is read on ONE track -- the official forecast (NHC OFCL, JTWC's
warning for the other basins; a consensus or the GFS tracker for an invest,
and the SHIPS track as a last resort) -- so a difference between the lines is
a difference in the forecast environment, not in where each model put the
storm. Each model's newest cycle at or before the track's init is used, its
leads offset by the gap.

USAGE: python3 tc_shear_fcst.py <storm id> [--out PNG]
       (also reached as `tc_diagnostics.py shearfcst <storm id>`)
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
import json
import math
import time
import tempfile
import argparse
import logging
from datetime import datetime, timedelta

import numpy as np
import requests

import tc_diagnostics as tcd       # theme, ids, b-deck, favorability bins
import matplotlib.pyplot as plt
import matplotlib.patheffects as pe
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

# FrostByte in-map watermark (guarded; never fatal).
try:
    from fb_watermark import draw_map_watermark
except Exception:                                        # noqa: BLE001
    draw_map_watermark = None

UTC = tcd.UTC
STEXT = "https://ftp.nhc.noaa.gov/atcf/stext/"
NOMADS_FILTER = tcd.NOMADS_FILTER
UA = {"User-Agent": "FrostByte/1.0 (frostbyte weather graphics)"}
CACHE_PATH = os.path.join(tcd.CACHE_DIR, "tc_shear_fcst_{atcf}.json")

LEADS = tuple(range(0, 121, 12))       # hours past the track's init
LEVELS = (200, 850)
MAX_TRACK_AGE_H = 30                   # an older official track is a dead storm's

# The house tropical colors (tropical_atl's MODEL_COLORS) so a line here reads
# as the same model it is on the spaghetti and intensity charts.
SOURCES = (
    # key       label            color
    ("ships", "SHIPS (NHC)", "#E8873A"),
    ("gfs", "GFS", "#3B82F6"),
    ("ifs", "ECMWF IFS", "#FFE14D"),
    ("aifs", "ECMWF AIFS", "#00E5A0"),
)
# Where each ECMWF system's files live under fb_ecmwf_open, and how often it
# posts a lead: the IFS every 3 h (to 144), the AIFS every 6 h.
_EC_PRODUCT = {"ifs": "ifs", "aifs": "aifs-single"}
_EC_MAX_FHR = {"ifs": 144, "aifs": 360}
_EC_LATENCY_H = {"ifs": 7, "aifs": 5}

# Track preference. The official forecast first; an invest has none, so a
# consensus, then the GFS tracker. Each is taken at its newest cycle.
TRACK_TECHS = (
    ("OFCL", "NHC official"), ("JTWC", "JTWC warning"),
    ("TVCN", "TVCN consensus"), ("TVCA", "TVCA consensus"),
    ("TVCE", "TVCE consensus"), ("TVCX", "TVCX consensus"),
    ("CONW", "CONW consensus"), ("AVNO", "GFS tracker"),
    ("AVNI", "GFS tracker"), ("AEMN", "GEFS mean"), ("UKM", "UKMET tracker"),
    ("CMC", "CMC tracker"),
)


def _log(msg):
    tcd._dbg(msg)


# =============================================================================
#  SHIPS
# =============================================================================
_SHIPS_ROWS = {
    "TIME (HR)": "tau", "SHEAR (KT)": "shear", "SHEAR DIR": "sdir",
    "V (KT) LAND": "vland", "V (KT) LGEM": "vlgem",
    "LAT (DEG N)": "lat", "LONG(DEG W)": "lonw",
}


def _ships_num(tok):
    try:
        return float(tok)
    except ValueError:
        return np.nan                                    # N/A, LOST, xx


def parse_ships(text):
    """The rows this chart wants out of one SHIPS text, or None. Columns are
    whitespace-separated after the label; the labels are fixed-width but carry
    their own spaces, so each is matched by prefix."""
    rows = {}
    cycle = name = None
    for line in text.splitlines():
        if cycle is None:
            m = re.search(r"\*\s+(\S+)?\s+([A-Z]{2}\d{6})\s+(\d\d/\d\d/\d\d)\s+(\d\d) UTC", line)
            if m:
                name = (m.group(1) or "").strip() or None
                try:
                    cycle = datetime.strptime(f"{m.group(3)} {m.group(4)}",
                                              "%m/%d/%y %H").replace(tzinfo=UTC)
                except ValueError:
                    pass
        for label, key in _SHIPS_ROWS.items():
            if line.startswith(label) and key not in rows:
                rows[key] = [_ships_num(t) for t in line[len(label):].split()]
    if "tau" not in rows or "shear" not in rows:
        return None
    n = len(rows["tau"])
    out = {k: np.array((v + [np.nan] * n)[:n], dtype=float) for k, v in rows.items()}
    out["cycle"] = cycle
    out["name"] = name if name and name not in ("INVEST", "NONAME") else None
    if "lonw" in out:
        out["lon"] = -out.pop("lonw")
    return out


def fetch_ships(ids, timeout=20):
    """The newest SHIPS forecast for this storm, parsed; None when NHC has
    none (every basin but AL/EP/CP, and a storm SHIPS has not been run on)."""
    if ids["basin"] not in ("AL", "EP", "CP"):
        return None
    tail = f"{ids['basin']}{ids['num']}{ids['year'][2:]}_ships.txt"
    try:
        r = requests.get(STEXT, headers=UA, timeout=timeout)
        r.raise_for_status()
    except Exception as e:                               # noqa: BLE001
        _log(f"SHIPS: listing unreachable ({e})")
        return None
    names = sorted(set(re.findall(r'href="(\d{8}' + re.escape(tail) + r')"', r.text)))
    if not names:
        _log(f"SHIPS: nothing posted for {ids['atcf']}")
        return None
    try:
        t = requests.get(STEXT + names[-1], headers=UA, timeout=timeout)
        t.raise_for_status()
    except Exception as e:                               # noqa: BLE001
        _log(f"SHIPS: {names[-1]} unreachable ({e})")
        return None
    s = parse_ships(t.text)
    if s is None:
        _log(f"SHIPS: {names[-1]} did not parse")
    else:
        _log(f"SHIPS: {names[-1]}")
    return s


# =============================================================================
#  The track every model is read along
# =============================================================================
def _ll(tok):
    tok = tok.strip()
    if not tok or tok[-1] not in "NSEW":
        return np.nan
    v = float(tok[:-1]) / 10.0
    return -v if tok[-1] in "SW" else v


def parse_adeck_tracks(text):
    """{tech: {cycle_dt: [(tau, lat, lon, vmax)]}} from raw a-deck text. Wind-
    radius rows repeat a tau; the first row of each tau is kept."""
    out = {}
    wanted = {t for t, _ in TRACK_TECHS}
    for line in text.splitlines():
        p = [x.strip() for x in line.split(",")]
        if len(p) < 9 or p[4] not in wanted:
            continue
        try:
            cyc = datetime.strptime(p[2], "%Y%m%d%H").replace(tzinfo=UTC)
            tau = int(p[5])
            la, lo = _ll(p[6]), _ll(p[7])
            vm = float(p[8]) if p[8] else np.nan
        except ValueError:
            continue
        if not (np.isfinite(la) and np.isfinite(lo)) or (la == 0 and lo == 0):
            continue
        pts = out.setdefault(p[4], {}).setdefault(cyc, {})
        pts.setdefault(tau, (tau, la, lo, vm if vm > 0 else np.nan))
    return {tech: {c: sorted(v.values()) for c, v in cycs.items()}
            for tech, cycs in out.items()}


def _unwrap(lons):
    lons = np.asarray(lons, dtype=float)
    return np.degrees(np.unwrap(np.radians(lons)))


def interp_track(pts, leads=LEADS):
    """(lat, lon, vmax) arrays on `leads` from a track's own taus; NaN past
    its last point (a forecast is never extrapolated)."""
    taus = np.array([p[0] for p in pts], dtype=float)
    lat = np.array([p[1] for p in pts], dtype=float)
    lon = _unwrap([p[2] for p in pts])
    vm = np.array([p[3] for p in pts], dtype=float)
    L = np.asarray(leads, dtype=float)
    ok = L <= taus.max()
    la = np.where(ok, np.interp(L, taus, lat), np.nan)
    lo = np.where(ok, np.interp(L, taus, lon), np.nan)
    lo = ((lo + 180.0) % 360.0) - 180.0
    fv = np.isfinite(vm)
    v = (np.where(ok, np.interp(L, taus[fv], vm[fv]), np.nan)
         if fv.sum() >= 2 else np.full(len(L), np.nan))
    return la, lo, v


def jtwc_warning_track(ids, timeout=12):
    """JTWC's official forecast from its text warning, as a-deck-style points,
    plus its init; (None, None) when there is no warning. The public JTWC
    a-deck carries no JTWC line (checked on 25W, 2026-09-24), so the warning
    -- tropical_wpac's own parser -- is the official track for every basin
    NHC does not forecast."""
    import subprocess
    try:
        from tropical_wpac import parse_jtwc_warning_text
    except Exception as e:                               # noqa: BLE001
        _log(f"JTWC warning parser unavailable ({e})")
        return None, None
    b_n = f"{ids['basin'].lower()}{ids['num']}"
    yy = ids["year"][2:]
    for url in (f"https://www.metoc.navy.mil/jtwc/products/{b_n}{yy}web.txt",
                f"https://www.metoc.navy.mil/jtwc/products/warnings/{b_n}{yy}web.txt",
                f"https://www.metoc.navy.mil/jtwc/products/{b_n}{yy}.tcw",
                f"https://www.metoc.navy.mil/jtwc/products/{b_n}web.txt"):
        try:
            # curl -k, as tropical_wpac does: the metoc certificate chain does
            # not verify against certifi.
            r = subprocess.run(["curl", "-s", "-k", "-A", UA["User-Agent"], url],
                               capture_output=True, text=True, timeout=timeout)
            off = parse_jtwc_warning_text(r.stdout or "")
        except Exception:                                # noqa: BLE001
            continue
        if off is not None and len(off["fhr"]) >= 2:
            init = off["init"]
            if init.tzinfo is None:
                init = init.replace(tzinfo=UTC)
            return [(float(f), float(a), float(o), float(v)) for f, a, o, v in
                    zip(off["fhr"], off["lat"], off["lon"], off["vmax"])], init
    return None, None


def pick_track(ids, ships=None, now=None):
    """{init, lat, lon, vmax, label} on LEADS, or None. See TRACK_TECHS."""
    now = now or datetime.now(UTC)
    if ids["basin"] not in ("AL", "EP", "CP"):
        pts, init = jtwc_warning_track(ids)
        if pts and now - init <= timedelta(hours=MAX_TRACK_AGE_H):
            la, lo, v = interp_track(pts)
            if np.isfinite(la).sum() >= 2:
                return {"init": init, "lat": la, "lon": lo, "vmax": v,
                        "label": f"JTWC warning {init:%HZ %b %d}"}
    text = None
    try:
        import adeck_watch
        text = adeck_watch.fetch_adeck(ids["atcf"])
    except Exception as e:                               # noqa: BLE001
        _log(f"a-deck unavailable ({e})")
    tracks = parse_adeck_tracks(text) if text else {}
    for tech, label in TRACK_TECHS:
        cycs = tracks.get(tech)
        if not cycs:
            continue
        init = max(cycs)
        pts = cycs[init]
        if now - init > timedelta(hours=MAX_TRACK_AGE_H) or len(pts) < 2:
            continue
        la, lo, v = interp_track(pts)
        if np.isfinite(la).sum() < 2:
            continue
        return {"init": init, "lat": la, "lon": lo, "vmax": v,
                "label": f"{label} {init:%HZ %b %d}"}
    if ships and ships.get("cycle") and "lat" in ships:
        pts = [(t, a, o, v) for t, a, o, v in zip(ships["tau"], ships["lat"],
                                                  ships["lon"], ships.get("vland", ships["tau"] * np.nan))
               if np.isfinite(t) and np.isfinite(a) and np.isfinite(o)]
        if len(pts) >= 2:
            la, lo, v = interp_track(pts)
            return {"init": ships["cycle"], "lat": la, "lon": lo, "vmax": v,
                    "label": f"SHIPS track {ships['cycle']:%HZ %b %d}"}
    return None


# =============================================================================
#  Annulus-mean shear from any model grid
# =============================================================================
def shear_from_grid(lat_g, lon_g, du, dv, la, lo):
    """(magnitude kt, heading deg) of the annulus-mean 200-850 hPa vector at
    (la, lo). The grid may be any longitude convention and either latitude
    order: it is re-expressed in degrees EAST OF THE POINT, so a box across
    the prime meridian or the date line reads the same as any other. Uses
    tc_diagnostics' ring (180-420 nmi) so the forecast matches the trend."""
    from scipy.interpolate import RegularGridInterpolator
    lat_g = np.asarray(lat_g, dtype=float)
    du, dv = np.asarray(du, dtype=float), np.asarray(dv, dtype=float)
    if lat_g[0] > lat_g[-1]:
        lat_g, du, dv = lat_g[::-1], du[::-1], dv[::-1]
    rel = ((np.asarray(lon_g, dtype=float) - lo + 180.0) % 360.0) - 180.0
    keep = np.abs(rel) <= 15.0
    rel, du, dv = rel[keep], du[:, keep], dv[:, keep]
    order = np.argsort(rel)
    rel, du, dv = rel[order], du[:, order], dv[:, order]
    rows = (lat_g >= la - 10.0) & (lat_g <= la + 10.0)
    lat_g, du, dv = lat_g[rows], du[rows], dv[rows]
    if lat_g.size < 2 or rel.size < 2:
        return np.nan, np.nan
    las, los = tcd._ring_pts(la, 0.0)
    pts = np.column_stack([las, los])
    um = np.nanmean(RegularGridInterpolator((lat_g, rel), du, bounds_error=False,
                                            fill_value=np.nan)(pts))
    vm = np.nanmean(RegularGridInterpolator((lat_g, rel), dv, bounds_error=False,
                                            fill_value=np.nan)(pts))
    if not (np.isfinite(um) and np.isfinite(vm)):
        return np.nan, np.nan
    return (math.hypot(um, vm) * 1.94384,
            (math.degrees(math.atan2(um, vm)) + 360.0) % 360.0)


def _read_uv_grib(blob):
    """(lat, lon, du, dv) from GRIB bytes holding u and v at 200 and 850."""
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
    tf.write(blob)
    tf.close()
    try:
        ds = xr.open_dataset(tf.name, engine="cfgrib", backend_kwargs=dict(
            indexpath="", filter_by_keys={"typeOfLevel": "isobaricInhPa"}))
        try:
            lat = ds["latitude"].values.astype(float)
            lon = ds["longitude"].values.astype(float)
            du = (ds["u"].sel(isobaricInhPa=200).values
                  - ds["u"].sel(isobaricInhPa=850).values)
            dv = (ds["v"].sel(isobaricInhPa=200).values
                  - ds["v"].sel(isobaricInhPa=850).values)
        finally:
            ds.close()
    finally:
        try:
            os.unlink(tf.name)
        except OSError:
            pass
    return lat, lon, du, dv


# =============================================================================
#  Model reads along the track
# =============================================================================
class _Cache:
    """Per-storm JSON of shear already computed, keyed by model, cycle, lead
    and point, so a rerun on the same cycles fetches nothing."""

    def __init__(self, atcf):
        self.path = CACHE_PATH.format(atcf=atcf)
        try:
            with open(self.path) as fh:
                self.d = json.load(fh)
        except Exception:                                # noqa: BLE001
            self.d = {}

    @staticmethod
    def key(model, cyc, fhr, la, lo):
        return f"{model}|{cyc:%Y%m%d%H}|{int(fhr)}|{la:.2f}|{lo:.2f}"

    def get(self, *k):
        v = self.d.get(self.key(*k))
        return tuple(v) if v else None

    def put(self, val, *k):
        self.d[self.key(*k)] = [float(val[0]), float(val[1])]

    def save(self):
        cutoff = (datetime.now(UTC) - timedelta(days=3)).strftime("%Y%m%d%H")
        self.d = {k: v for k, v in self.d.items() if k.split("|")[1] >= cutoff}
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            with open(self.path, "w") as fh:
                json.dump(self.d, fh)
        except OSError:
            pass


def _gfs_box(cyc, fhr, la, lo, half=12.0, timeout=45):
    """GRIB bytes (u, v at 200/850) of one GFS lead over a box around the point,
    or None (not posted, refused, or throttled)."""
    lo0, lo1 = lo - half, lo + half
    if lo0 < -180.0 or lo1 > 180.0:                      # straddles the date line:
        lo0, lo1 = (lo % 360.0) - half, (lo % 360.0) + half   # ask in 0..360
    q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
         f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{int(fhr):03d}&var_UGRD=on&var_VGRD=on"
         + "".join(f"&lev_{l}_mb=on" for l in LEVELS)
         + f"&subregion=&leftlon={lo0:.2f}&rightlon={lo1:.2f}"
           f"&toplat={min(89.0, la + half):.2f}&bottomlat={max(-89.0, la - half):.2f}")
    try:
        r = requests.get(NOMADS_FILTER + q, headers=UA, timeout=timeout,
                         allow_redirects=False)
    except Exception:                                    # noqa: BLE001
        return None
    if r.status_code != 200 or len(r.content) < 1500 or r.content[:1] == b"<":
        return None
    return r.content


def _gfs_cycle(init, now):
    """Newest GFS cycle at or before `init` whose f120 is posted (a HEAD-free
    probe: the grib filter answers a tiny one-level box)."""
    for back in range(0, 4):
        cyc = init - timedelta(hours=6 * back)
        if now - cyc < timedelta(hours=3, minutes=30):
            continue
        fhr = int((init - cyc).total_seconds() // 3600) + LEADS[-1]
        q = (f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
             f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{fhr:03d}&var_UGRD=on&lev_200_mb=on"
             f"&subregion=&leftlon=0&rightlon=1&toplat=1&bottomlat=0")
        try:
            r = requests.get(NOMADS_FILTER + q, headers=UA, timeout=30,
                             allow_redirects=False)
            if r.status_code == 200 and r.content[:4] == b"GRIB":
                return cyc
        except Exception:                                # noqa: BLE001
            pass
    return None


def gfs_along(track, cache, now):
    cyc = _gfs_cycle(track["init"], now)
    if cyc is None:
        _log("GFS: no cycle at or before the track's init is posted to f120")
        return None, None
    off = int((track["init"] - cyc).total_seconds() // 3600)
    mag, hdg = np.full(len(LEADS), np.nan), np.full(len(LEADS), np.nan)
    got = 0
    for i, L in enumerate(LEADS):
        la, lo = track["lat"][i], track["lon"][i]
        if not (np.isfinite(la) and np.isfinite(lo)):
            continue
        fhr = L + off
        hit = cache.get("gfs", cyc, fhr, la, lo)
        if hit is None:
            blob = _gfs_box(cyc, fhr, la, lo)
            if blob is None:
                _log(f"GFS {cyc:%Y%m%d%H} f{fhr:03d}: not available")
                continue
            try:
                hit = shear_from_grid(*_read_uv_grib(blob), la, lo)
            except Exception as e:                       # noqa: BLE001
                _log(f"GFS f{fhr:03d}: unreadable ({e})")
                continue
            cache.put(hit, "gfs", cyc, fhr, la, lo)
            time.sleep(0.5)
        mag[i], hdg[i] = hit
        got += 1
    _log(f"GFS {cyc:%Y%m%d%H}: {got}/{np.isfinite(track['lat']).sum()} leads")
    return (mag, hdg), cyc


def _ec_cycle(model, init, now, need_fhr):
    """Newest ECMWF cycle at or before `init` with the lead `need_fhr` hours
    past init posted (probed on that step's own index)."""
    import fb_ecmwf_open as eo
    step = 6 if model == "aifs" else 3
    for back in range(0, 5):
        cyc = init - timedelta(hours=6 * back)
        if now - cyc < timedelta(hours=_EC_LATENCY_H[model]):
            continue
        off = int((init - cyc).total_seconds() // 3600)
        fhr = off + need_fhr
        if fhr > _EC_MAX_FHR[model] or fhr % step:
            continue
        try:
            if eo.index(cyc, fhr):
                return cyc
        except Exception:                                # noqa: BLE001
            continue
    return None


def ecmwf_along(model, track, cache, now):
    import fb_ecmwf_open as eo
    eo.set_product(_EC_PRODUCT[model])
    last = max(L for L, la in zip(LEADS, track["lat"]) if np.isfinite(la))
    cyc = _ec_cycle(model, track["init"], now, last)
    if cyc is None:
        # 06/18Z IFS stops at 90 h; settle for a shorter reach before nothing.
        cyc = _ec_cycle(model, track["init"], now, min(last, 72))
    if cyc is None:
        _log(f"{model.upper()}: no posted cycle reaches this track")
        return None, None
    off = int((track["init"] - cyc).total_seconds() // 3600)
    sel = [dict(param=p, levtype="pl", levelist=str(l)) for p in ("u", "v") for l in LEVELS]
    mag, hdg = np.full(len(LEADS), np.nan), np.full(len(LEADS), np.nan)
    got = 0
    for i, L in enumerate(LEADS):
        la, lo = track["lat"][i], track["lon"][i]
        if not (np.isfinite(la) and np.isfinite(lo)):
            continue
        fhr = L + off
        hit = cache.get(model, cyc, fhr, la, lo)
        if hit is None:
            try:
                blob = eo.fetch(cyc, fhr, sel)
                hit = shear_from_grid(*_read_uv_grib(blob), la, lo)
            except Exception as e:                       # noqa: BLE001
                _log(f"{model.upper()} {cyc:%Y%m%d%H} F{fhr:03d}: {e}")
                continue
            cache.put(hit, model, cyc, fhr, la, lo)
        mag[i], hdg[i] = hit
        got += 1
    _log(f"{model.upper()} {cyc:%Y%m%d%H}: {got}/{np.isfinite(track['lat']).sum()} leads")
    return (mag, hdg), cyc


def ships_on_leads(ships, track):
    """SHIPS shear/heading on LEADS, re-timed onto the track's init (SHIPS may
    be a cycle newer or older than the a-deck track)."""
    off = (ships["cycle"] - track["init"]).total_seconds() / 3600.0
    tau = ships["tau"] + off
    ok = np.isfinite(tau) & np.isfinite(ships["shear"])
    if ok.sum() < 2:
        return None
    L = np.asarray(LEADS, dtype=float)
    inside = (L >= tau[ok].min()) & (L <= tau[ok].max())
    mag = np.where(inside, np.interp(L, tau[ok], ships["shear"][ok]), np.nan)
    hdg = np.full(len(L), np.nan)
    if "sdir" in ships:
        okd = ok & np.isfinite(ships["sdir"])
        if okd.sum() >= 2:
            # SHIPS SHEAR DIR is meteorological -- where the shear comes FROM
            # (westerly shear = 270; checked against the model lines on Fay,
            # 2026-09-24: 301 beside our ~125). Turned to a heading TOWARD,
            # our sense, and interpolated as a vector.
            r = np.radians(ships["sdir"][okd] + 180.0)
            s = np.interp(L, tau[okd], np.sin(r))
            c = np.interp(L, tau[okd], np.cos(r))
            hdg = np.where(inside, (np.degrees(np.arctan2(s, c)) + 360.0) % 360.0, np.nan)
    return mag, hdg


# =============================================================================
#  The chart
# =============================================================================
def _valid_label(init, L):
    v = init + timedelta(hours=int(L))
    return f"{int(L)} h\n{v:%a %HZ}"


# An invest nobody has run a track for yet (no JTWC warning, no a-deck
# tracker inside MAX_TRACK_AGE_H, no SHIPS) is a finished run with nothing to
# make, not a failure: see tc_diagnostics.EXIT_NOTHING. The Tropical tab says
# it in these words (fb_trop_auto.NOTHING_SAID["shearfcst"]).
NOTHING_SAID = "no forecast track for it yet"


def plot_shear_forecast(ids, out_path, now=None):
    now = now or datetime.now(UTC)
    ships = fetch_ships(ids)
    track = pick_track(ids, ships, now)
    if track is None and tcd._is_invest(ids["atcf"]):
        return tcd._nothing(
            NOTHING_SAID,
            f"No forecast track has been run for {ids['atcf']} yet (no "
            f"warning, consensus or model tracker within {MAX_TRACK_AGE_H} h, "
            f"and no SHIPS), so there is no shear forecast to draw.")
    if track is None:
        print(f"SCRIPT FAILED: no forecast track for {ids['atcf']} -- no official "
              f"forecast, consensus or model tracker within "
              f"{MAX_TRACK_AGE_H} h, and no SHIPS run.")
        return False
    _log(f"track: {track['label']}")

    cache = _Cache(ids["atcf"])
    lines, cycles = {}, {}
    if ships is not None:
        s = ships_on_leads(ships, track)
        if s is not None:
            lines["ships"], cycles["ships"] = s, ships["cycle"]
    lines["gfs"], cycles["gfs"] = gfs_along(track, cache, now)
    for m in ("ifs", "aifs"):
        lines[m], cycles[m] = ecmwf_along(m, track, cache, now)
    cache.save()
    lines = {k: v for k, v in lines.items()
             if v is not None and np.isfinite(v[0]).any()}
    if not lines:
        print(f"SCRIPT FAILED: no model shear could be read along {ids['atcf']}'s "
              f"track (NOMADS and ECMWF open data both unavailable?).")
        return False

    name = (ships or {}).get("name")
    if not name:
        try:
            name = (tcd.fetch_bdeck(ids["atcf"]) or {}).get("name")
        except Exception:                                # noqa: BLE001
            name = None
    name = name or ids["short"]

    L = np.asarray(LEADS, dtype=float)
    reach = L[np.isfinite(track["lat"])]
    x1 = float(reach.max()) if reach.size else L[-1]

    fig = plt.figure(figsize=(13, 8.5))
    fig.set_facecolor(tcd.FIG_BG_COLOR)
    ax = fig.add_axes([0.07, 0.32, 0.86, 0.58])
    axd = fig.add_axes([0.07, 0.115, 0.86, 0.14], sharex=ax)
    for a in (ax, axd):
        a.set_facecolor(tcd.AXES_BG_COLOR)
    ax2 = ax.twinx()

    peak = max(float(np.nanmax(v[0])) for v in lines.values())
    ymax = max(35.0, peak * 1.35)          # headroom for the legend

    # Favorability bands behind the lines (the trend's own bins).
    for lo_, hi_, c, lab in tcd._SHEAR_BINS:
        lo_c, hi_c = max(0.0, lo_), min(ymax, hi_)
        if hi_c > lo_c:
            ax.axhspan(lo_c, hi_c, color=c, alpha=0.13, lw=0, zorder=0)

    colors = {k: c for k, _, c in SOURCES}
    labels = {k: lab for k, lab, _ in SOURCES}
    for k, _, _ in SOURCES:
        if k not in lines:
            continue
        mag = lines[k][0]
        ls = "--" if k == "ships" else "-"
        ax.plot(L, mag, color=colors[k], lw=3.0 if k != "ships" else 2.6, ls=ls,
                marker="o", ms=5.5, zorder=5)

    # Official intensity (right axis) -- what the shear is working against.
    v = track["vmax"]
    if np.isfinite(v).sum() >= 2:
        ax2.plot(L, v, color="white", lw=1.8, ls=":", zorder=3)
        ax2.set_ylim(0, max(80.0, float(np.nanmax(v)) + 25.0))
        ax2.set_ylabel("Forecast Intensity (kt)", weight="bold",
                       color=tcd.GLASS_ACCENT, path_effects=tcd.TEXT_OUTLINE)
    else:
        ax2.set_yticks([])
    ax2.tick_params(colors="white")

    ax.set_ylim(0, ymax)
    ax.set_xlim(-3, x1 + 3)
    ax.set_ylabel("200–850 hPa Shear (kt)", weight="bold",
                  color=tcd.GLASS_ACCENT, path_effects=tcd.TEXT_OUTLINE)
    ax.grid(True, color=tcd.GRID_COLOR, linestyle=":", alpha=0.5, zorder=0)
    plt.setp(ax.get_xticklabels(), visible=False)

    # Direction strip: one row per source, an arrow per lead pointing where
    # the shear vector points (toward).
    keys = [k for k, _, _ in SOURCES if k in lines]
    for row, k in enumerate(keys):
        y = len(keys) - 1 - row
        hdg = lines[k][1]
        ok = np.isfinite(hdg)
        if ok.any():
            q = axd.quiver(L[ok], np.full(ok.sum(), y), np.ones(ok.sum()), np.zeros(ok.sum()),
                           angles=(90.0 - hdg[ok]), scale=34, scale_units="width",
                           width=0.0042, color=colors[k], zorder=4, pivot="middle")
            q.set_path_effects([pe.withStroke(linewidth=2.2, foreground="black"), pe.Normal()])
    axd.set_ylim(-0.7, len(keys) - 0.3)
    axd.set_yticks(range(len(keys)))
    axd.set_yticklabels([labels[k] for k in reversed(keys)], fontsize=8)
    for t, k in zip(axd.get_yticklabels(), reversed(keys)):
        t.set_color(colors[k])
    axd.set_xticks(L[L <= x1])
    axd.set_xticklabels([_valid_label(track["init"], t) for t in L[L <= x1]], fontsize=8.5)
    axd.grid(True, axis="x", color=tcd.GRID_COLOR, linestyle=":", alpha=0.5)
    axd.set_xlabel(f"Hours from {track['init']:%HZ %a %b %d} · valid UTC",
                   weight="bold", color=tcd.GLASS_ACCENT, path_effects=tcd.TEXT_OUTLINE)
    axd.text(0.0, 1.04, "Shear heading (arrow points where the shear points)",
             transform=axd.transAxes, fontsize=8, color=tcd.BYLINE_GRAY, va="bottom")
    for a in (ax, ax2, axd):
        for sp in a.spines.values():
            sp.set_color(tcd.GLASS_ACCENT); sp.set_linewidth(2.0)

    def _cyc(k):
        c = cycles.get(k)
        return f" {c:%HZ %b %d}" if c else ""
    handles = [Line2D([0], [0], color=colors[k], lw=3.0, ls="--" if k == "ships" else "-",
                      marker="o", ms=5, label=labels[k] + _cyc(k)) for k in keys]
    if np.isfinite(v).sum() >= 2:
        handles.append(Line2D([0], [0], color="white", lw=1.8, ls=":",
                              label="Forecast intensity"))
    handles += [Patch(facecolor=c, edgecolor="none", alpha=0.55, label=lab)
                for _, _, c, lab in tcd._SHEAR_BINS]
    leg = ax.legend(handles=handles, loc="upper left", ncol=4, framealpha=0.9, fontsize=8.5)
    tcd.style_legend(leg)
    tcd._finalize_plot([ax, ax2, axd], [ax, ax2], [leg])

    title = f"Deep-Layer Shear Forecast  —  {name} ({ids['short']}, {ids['year']})"
    try:
        tcd.frost_header(fig, title, x0=0.07, x1=ax.get_position().x1)
    except Exception:                                    # noqa: BLE001
        fig.suptitle(title, color="white", weight="bold", fontsize=15)
    fig.text(0.07, 0.006,
             f"Along the {track['label']} track · GFS / ECMWF: 200–850 hPa vector "
             f"difference, 180–420 nmi annulus mean · SHIPS: NHC's own "
             f"(AL/EP/CP) · ECMWF open data CC-BY-4.0",
             color=tcd.BYLINE_GRAY, fontsize=7.5, ha="left", va="bottom")

    if draw_map_watermark:
        draw_map_watermark(ax)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    fig.savefig(out_path, dpi=200, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"Success: shear forecast {name} ({ids['atcf']}) -> {out_path} "
          f"({', '.join(labels[k] for k in keys)})")
    return True


def _main(argv=None):
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")
    ap = argparse.ArgumentParser(description="FrostByte deep-layer shear forecast.")
    ap.add_argument("storm", help="storm id/designation (e.g. AL062026, 25W)")
    ap.add_argument("--out", default=None, help="output PNG path")
    ap.add_argument("--year", default=None, help="override season year")
    args = ap.parse_args(argv)
    ids = tcd.resolve_ids(args.storm, default_year=args.year)
    if ids is None:
        print(f"SCRIPT FAILED: '{args.storm}' is not a recognizable storm id.")
        return 1
    out = args.out or os.path.join(tcd.OUTPUT_DIR, f"tc_shearfcst_{ids['atcf']}.png")
    ok = plot_shear_forecast(ids, out)
    if ok == tcd.NOTHING:
        return tcd.EXIT_NOTHING
    if ok:
        print(f"Saved: {os.path.abspath(out)}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_main())
