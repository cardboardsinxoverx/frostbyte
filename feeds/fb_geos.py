"""NASA's GEOS forward-processing forecast, read for its DUST.

Every dust chart the suite had before this was a POTENTIAL: wind over dry
ground under dry air, which says where dust could lift and nothing about
where the dust that lifted yesterday is today. GEOS carries dust as a tracer
(GOCART: five size bins, emitted, advected, settled and rained out), so a
plume leaving the Sahara is still a plume over the Caribbean five days on.

    dusmass   dust at the surface, kg/m3   -> ug/m3, what you breathe
    duexttau  dust optical depth (550 nm)  -> the haze overhead, what a
                                              satellite and the sun see
    slp       sea-level pressure, Pa       -> hPa, for the isobars under it

One collection (inst1_2d_hwl_Nx: hourly, global, 0.25 x 0.3125 degrees) off
NCCS's OPeNDAP server, no login. Runs: 00Z to 240 h, 12Z to 120 h, 06Z and
18Z to 30 h -- so the run that answers is the newest one that REACHES the
hour, which for day 3 is never the newest run. The time axis opens two hours
before the run; the index is computed from the axis's own stated start, not
from that habit.

No engine import and no matplotlib.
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
import logging
import re
from datetime import datetime, timedelta, timezone

import numpy as np

BASE = ("https://opendap.nccs.nasa.gov/dods/GEOS-5/fp/0.25_deg/fcast/"
        "inst1_2d_hwl_Nx")
HORIZON_H = {0: 240, 6: 30, 12: 120, 18: 30}
DLAT, DLON = 0.25, 0.3125
NLAT, NLON = 721, 1152
_UA = {"User-Agent": "FrostByte/1.0"}
CREDIT = "NASA GMAO GEOS FP (GOCART dust tracer)"
_MON = {m: i + 1 for i, m in enumerate(
    "jan feb mar apr may jun jul aug sep oct nov dec".split())}

# var -> (scale to display units, units, what it is)
FIELDS = {"dusmass": (1e9, "µg/m³", "Surface Dust Concentration"),
          "duexttau": (1.0, "", "Dust Optical Depth (550 nm)")}

_RUNS = {}       # listing, once per process
_AXIS = {}       # run name -> (first time, count)


def _get(url, timeout=90):
    import requests
    r = requests.get(url, headers=_UA, timeout=timeout)
    r.raise_for_status()
    return r.text


def posted_runs():
    """Run names on the server ('20260919_00'), newest first."""
    if "v" not in _RUNS:
        names = set(re.findall(r"inst1_2d_hwl_Nx\.(\d{8}_\d{2})\b", _get(BASE)))
        _RUNS["v"] = sorted(names, reverse=True)
    return _RUNS["v"]


def run_time(name):
    return datetime.strptime(name, "%Y%m%d_%H").replace(tzinfo=timezone.utc)


def parse_grads_time(text):
    """'22z18sep2026' -> datetime (GrADS's spelling, in the .das)."""
    m = re.match(r"(\d{1,2})(?::\d\d)?z(\d{1,2})([a-z]{3})(\d{4})",
                 text.strip().strip('"').lower())
    if not m:
        return None
    return datetime(int(m.group(4)), _MON[m.group(3)], int(m.group(2)),
                    int(m.group(1)), tzinfo=timezone.utc)


def time_axis(name):
    """(first time, number of hourly steps) of one run's aggregation."""
    if name not in _AXIS:
        das = _get(f"{BASE}/inst1_2d_hwl_Nx.{name}.das")
        blk = re.search(r"\n\s*time \{(.*?)\}", das, re.S)
        first = blk and re.search(r'minimum "([^"]+)"', blk.group(1))
        last = blk and re.search(r'maximum "([^"]+)"', blk.group(1))
        t0 = parse_grads_time(first.group(1)) if first else None
        t1 = parse_grads_time(last.group(1)) if last else None
        if t0 is None or t1 is None:
            return None
        _AXIS[name] = (t0, int((t1 - t0).total_seconds() // 3600) + 1)
    return _AXIS[name]


def pick_runs(valid, names=None, now=None):
    """The runs that can answer for `valid`, best first: the newest whose
    horizon reaches it. A run is never asked for an hour before itself."""
    out = []
    for name in (names if names is not None else posted_runs()):
        run = run_time(name)
        if run <= valid <= run + timedelta(hours=HORIZON_H.get(run.hour, 30)):
            out.append(name)
    return out


def box_index(extent):
    """[(i0, i1, lon_shift)] longitude slices and (j0, j1) for a
    [w, e, s, n] box. A box that crosses the antimeridian comes back as two
    slices, the second shifted 360 so the mesh stays monotonic."""
    w, e, s, n = [float(x) for x in extent]
    j0 = max(0, int(np.floor((s + 90.0) / DLAT)))
    j1 = min(NLAT - 1, int(np.ceil((n + 90.0) / DLAT)))

    def col(lon):
        return int(round((lon + 180.0) / DLON))
    if e - w >= 359.0:
        return [(0, NLON - 1, 0.0)], (j0, j1)
    shift = 0.0
    while w < -180.0:
        w, e, shift = w + 360.0, e + 360.0, shift - 360.0
    while w >= 180.0:
        w, e, shift = w - 360.0, e - 360.0, shift + 360.0
    if e <= 180.0 - DLON:
        return [(max(0, col(w)), min(NLON - 1, col(e)), shift)], (j0, j1)
    return [(max(0, col(w)), NLON - 1, shift),
            (0, min(NLON - 1, col(e - 360.0)), shift + 360.0)], (j0, j1)


def parse_ascii(text, nj, ni):
    """One [1][nj][ni] variable out of a DODS .ascii reply."""
    rows = []
    for ln in text.splitlines():
        if ln.startswith("[0]["):
            rows.append(np.array(ln.split(",")[1:], dtype="float64"))
            if len(rows) == nj:
                break
    if len(rows) != nj or any(r.size != ni for r in rows):
        return None
    a = np.vstack(rows)
    a[np.abs(a) > 1e14] = np.nan
    return a


def fetch(var, valid, extent, stride=None, want_slp=True):
    """-> dict(vals, slp, lon2d, lat2d, run, valid, fhr) for the hour `valid`
    over `extent`, in display units; None with the reason logged."""
    valid = valid.replace(minute=0, second=0, microsecond=0)
    try:
        names = pick_runs(valid)
    except Exception as e:
        logging.error(f"GEOS: the NCCS OPeNDAP listing did not answer ({e}).")
        return None
    if not names:
        logging.error(
            f"No posted GEOS run reaches {valid:%d %b %HZ}: the 00Z run goes "
            f"to 240 hours, the 12Z to 120, the 06Z and 18Z to 30.")
        return None
    slices, (j0, j1) = box_index(extent)
    if stride is None:
        npts = (j1 - j0 + 1) * sum(b - a + 1 for a, b, _ in slices)
        stride = max(1, int(np.ceil(np.sqrt(npts / 160000.0))))
    for name in names[:3]:
        try:
            ax = time_axis(name)
            if ax is None:
                continue
            t = int((valid - ax[0]).total_seconds() // 3600)
            if not 0 <= t < ax[1]:
                continue            # still being aggregated
            want = [var] + (["slp"] if want_slp else [])
            parts = {v: [] for v in want}
            lons = []
            nj = len(range(j0, j1 + 1, stride))
            for i0, i1, shift in slices:
                ni = len(range(i0, i1 + 1, stride))
                ce = ",".join(f"{v}[{t}:{t}][{j0}:{stride}:{j1}]"
                              f"[{i0}:{stride}:{i1}]" for v in want)
                txt = _get(f"{BASE}/inst1_2d_hwl_Nx.{name}.ascii?{ce}",
                           timeout=180)
                chunks = re.split(r"\n(?=\w+, \[)", txt)
                for v in want:
                    blk = next((c for c in chunks
                                if c.lstrip().startswith(v + ",")), "")
                    a = parse_ascii(blk, nj, ni)
                    if a is None:
                        raise ValueError(f"short reply for {v}")
                    parts[v].append(a)
                lons.append(-180.0 + DLON * np.arange(i0, i1 + 1, stride)
                            + shift)
            vals = np.hstack(parts[var]) * FIELDS[var][0]
            if not np.isfinite(vals).any():
                continue
            lon = np.concatenate(lons)
            lat = -90.0 + DLAT * np.arange(j0, j1 + 1, stride)
            lon2d, lat2d = np.meshgrid(lon, lat)
            run = run_time(name)
            return dict(vals=vals, lon2d=lon2d, lat2d=lat2d, run=run,
                        slp=(np.hstack(parts["slp"]) / 100.0
                             if want_slp else None),
                        valid=valid, var=var,
                        fhr=int((valid - run).total_seconds() // 3600))
        except Exception as e:
            logging.warning(f"GEOS run {name}: {e}; trying the one before.")
    logging.error("GEOS dust: no run answered for this hour.")
    return None
