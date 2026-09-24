"""Take a tropical cyclone's own circulation out of a shear map.

WHY. A deep-layer shear map is the 200 hPa wind minus the 850 hPa wind at
every grid point. Around a hurricane those two winds are the storm itself --
a cyclone at 850, an outflow anticyclone at 200, turning opposite ways -- so
their difference is a large vector that ROTATES around the eye. On Polo
(135 kt, 2026-09-24 12Z) GFS read 46 kt from 345 at the center and 18-33 kt
from four different directions 300 km out, while SHIPS said 8 kt from 110,
CIMSS 8.7 kt from 149 and the 200-800 km ring mean 8.6 kt from 85. The map
was drawing the storm, not the shear on it.

WHAT. The standard reading of "the shear on a storm" is the area mean over a
ring around it (SHIPS, CIMSS, and tc_diagnostics' trend, 180-420 nmi), where
the symmetric vortex cancels. So inside R_IN of each storm the field becomes
that ring mean -- the environmental shear the storm feels -- blended back to
the raw field by R_OUT. Outside R_OUT nothing changes.

Each storm is first RE-CENTERED on the model's own 850 hPa vorticity max
near the position given: a model's vortex is rarely exactly on the official
fix, and at a forecast hour it can be a few hundred km from the official
track.

numpy + scipy only; the engines and the storm globe both import it.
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
import math

import numpy as np

KM_PER_DEG = 111.195
R_IN_KM = 500.0          # replaced outright
R_OUT_KM = 650.0         # blended back to the raw field by here
RING_KM = (333.0, 778.0)  # 180-420 nmi: tc_diagnostics' annulus, and SHIPS'-ish
KT = 1.943844


def _mesh(lon, lat):
    lon = np.asarray(lon, dtype="float64")
    lat = np.asarray(lat, dtype="float64")
    if lon.ndim == 1 and lat.ndim == 1:
        return np.meshgrid(lon, lat)
    return lon, lat


def _dist_km(LON, LAT, la, lo):
    """Great-circle-ish distance (equirectangular about the point; exact
    enough inside 1000 km) in any longitude convention."""
    dlon = ((LON - lo + 180.0) % 360.0) - 180.0
    dx = dlon * KM_PER_DEG * math.cos(math.radians(la))
    dy = (LAT - la) * KM_PER_DEG
    return np.hypot(dx, dy)


def _vorticity(LON, LAT, u, v):
    """Relative vorticity (s^-1) on a regular lat/lon mesh, centered
    differences, either row order."""
    dlon = np.gradient(LON, axis=1)
    dlon = ((dlon + 180.0) % 360.0) - 180.0
    dx = dlon * KM_PER_DEG * 1e3 * np.cos(np.radians(LAT))
    dy = np.gradient(LAT, axis=0) * KM_PER_DEG * 1e3
    with np.errstate(divide="ignore", invalid="ignore"):
        z = (np.gradient(v, axis=1) / dx) - (np.gradient(u, axis=0) / dy)
    return np.where(np.isfinite(z), z, 0.0)


def recenter(LON, LAT, u850, v850, la, lo, search_km=250.0, zeta=None):
    """(lat, lon) of the model's vortex near (la, lo): the max of smoothed
    850 hPa vorticity (sign by hemisphere) within `search_km`. The point
    given comes back unchanged when there is nothing to search."""
    if u850 is None or v850 is None:
        return la, lo
    r = _dist_km(LON, LAT, la, lo)
    win = r <= search_km
    if not win.any():
        return la, lo
    if zeta is None:
        zeta = smoothed_vorticity(LON, LAT, u850, v850)
    z = np.where(win, zeta * (1.0 if la >= 0 else -1.0), -np.inf)
    k = np.unravel_index(int(np.argmax(z)), z.shape)
    if not np.isfinite(z[k]) or z[k] <= 0:
        return la, lo
    lo2 = ((float(LON[k]) + 180.0) % 360.0) - 180.0
    return float(LAT[k]), lo2


def smoothed_vorticity(LON, LAT, u850, v850, sigma_deg=0.75):
    """850 hPa vorticity smoothed over ~1.5 deg, so a vortex has ONE max and
    a grid-scale speck in the eyewall does not win."""
    from scipy.ndimage import gaussian_filter
    try:
        res = abs(float(LAT[1, 0] - LAT[0, 0])) or 0.25
    except Exception:                                     # noqa: BLE001
        res = 0.25
    sig = max(0.5, sigma_deg / res)
    u = gaussian_filter(np.nan_to_num(np.asarray(u850, dtype="float64")), sig, mode="nearest")
    v = gaussian_filter(np.nan_to_num(np.asarray(v850, dtype="float64")), sig, mode="nearest")
    return _vorticity(LON, LAT, u, v)


def ring_mean(LON, LAT, du, dv, la, lo, ring=RING_KM):
    """(u, v) mean of the shear vector over the ring around (la, lo),
    cos-lat weighted so a ring near the pole is not all its north half."""
    r = _dist_km(LON, LAT, la, lo)
    m = (r >= ring[0]) & (r < ring[1]) & np.isfinite(du) & np.isfinite(dv)
    if m.sum() < 8:
        return None
    w = np.cos(np.radians(LAT[m]))
    return float(np.sum(du[m] * w) / w.sum()), float(np.sum(dv[m] * w) / w.sum())


def remove(lon, lat, du, dv, centers, u850=None, v850=None,
           search_km=250.0, r_in=R_IN_KM, r_out=R_OUT_KM):
    """The shear vector with each storm's own circulation taken out.

    `lon`/`lat` are 1-D axes or 2-D meshes of a regular grid; `du`/`dv` the
    200-850 (or 500-850) vector in any unit; `centers` an iterable of
    (lat, lon) or (lat, lon, search_km). Returns (du, dv, found) where
    `found` lists (lat, lon, env_mag_same_unit, env_heading_toward) per
    storm actually treated -- the environmental shear it was given."""
    LON, LAT = _mesh(lon, lat)
    du = np.array(du, dtype="float64", copy=True)
    dv = np.array(dv, dtype="float64", copy=True)
    centers = [c for c in (centers or ())
               if c is not None and np.isfinite(c[0]) and np.isfinite(c[1])]
    if not centers:
        return du, dv, []
    zeta = (smoothed_vorticity(LON, LAT, u850, v850)
            if u850 is not None and v850 is not None else None)
    du0, dv0 = du.copy(), dv.copy()          # ring means off the RAW field
    found = []
    for c in centers:
        la, lo = float(c[0]), float(c[1])
        sk = float(c[2]) if len(c) > 2 and c[2] else search_km
        if zeta is not None:
            la, lo = recenter(LON, LAT, u850, v850, la, lo, sk, zeta=zeta)
        env = ring_mean(LON, LAT, du0, dv0, la, lo)
        if env is None:
            continue
        r = _dist_km(LON, LAT, la, lo)
        w = np.clip((r_out - r) / max(r_out - r_in, 1e-6), 0.0, 1.0)
        w = 0.5 - 0.5 * np.cos(np.pi * w)     # smooth 0..1 across the band
        near = w > 0
        du[near] = du[near] * (1 - w[near]) + env[0] * w[near]
        dv[near] = dv[near] * (1 - w[near]) + env[1] * w[near]
        found.append((la, lo, math.hypot(*env),
                      (math.degrees(math.atan2(env[0], env[1])) + 360.0) % 360.0))
    return du, dv, found


# ---------------------------------------------------------------------------
# Where the storms are at a chart's valid time, for the engines, which know
# nothing about storms. The live list (fb_storm_globe.live_systems) and each
# system's official forecast track (tc_shear_fcst.pick_track: NHC OFCL, JTWC's
# warning, a consensus for an invest) -- kept an hour on disk, because a fan
# is dozens of frames in forked workers and each would otherwise fetch every
# a-deck again.
# ---------------------------------------------------------------------------
TRACKS_TTL_S = 3600
SEARCH_KM_PER_H = 1.5     # the model's storm drifts off the official track


def _tracks_path():
    import os
    import fb_paths
    return os.path.join(fb_paths.CACHE_DIR, "tc_vortex_tracks.json")


def _refresh_tracks():
    """Fetch the live systems and their official tracks and write the cache.
    Runs in a SUBPROCESS of its own (see _load_tracks): tc_diagnostics and
    tropical_wpac restyle matplotlib's rcParams when imported, which must not
    happen inside an engine that is halfway through drawing a chart."""
    import json
    import os
    import fb_storm_globe
    import tc_diagnostics as tcd
    import tc_shear_fcst as tsf
    tracks = []
    for s in fb_storm_globe.live_systems() or []:
        ids = tcd.resolve_ids(s.get("id"))
        if ids is None:
            continue
        try:
            tr = tsf.pick_track(ids)
        except Exception:                                 # noqa: BLE001
            tr = None
        if tr is not None:
            tracks.append({"id": ids["atcf"], "init": tr["init"].isoformat(),
                           "tau": list(tsf.LEADS),
                           "lat": [float(x) for x in tr["lat"]],
                           "lon": [float(x) for x in tr["lon"]]})
            continue
        try:
            la, lo = float(s["lat"]), float(s["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        # no forecast track: the fix alone, good for the hours around it
        tracks.append({"id": ids["atcf"], "init": None, "tau": [0],
                       "lat": [la], "lon": [lo]})
    path = _tracks_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + f".{os.getpid()}"
    with open(tmp, "w") as fh:
        json.dump({"made": __import__("time").time(), "tracks": tracks}, fh)
    os.replace(tmp, path)
    return tracks


def _read_tracks(max_age_s):
    import json
    import os
    import time
    try:
        with open(_tracks_path()) as fh:
            d = json.load(fh)
        if time.time() - float(d.get("made", 0)) <= max_age_s:
            return d.get("tracks") or []
    except (OSError, ValueError, TypeError):
        pass
    return None


def _load_tracks():
    """The cached tracks, refreshed at most hourly. One refresher at a time:
    a fan's frame workers that find the cache stale together wait for the
    one that took the lock instead of each fetching every a-deck."""
    import os
    import subprocess
    import sys
    import time
    got = _read_tracks(TRACKS_TTL_S)
    if got is not None:
        return got
    lock = _tracks_path() + ".lock"
    try:
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.close(fd)
        owner = True
    except FileExistsError:
        try:
            owner = time.time() - os.path.getmtime(lock) > 240   # abandoned
        except OSError:
            owner = False
    if owner:
        try:
            subprocess.run([sys.executable, os.path.abspath(__file__),
                            "--refresh-tracks"], timeout=180,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:                                 # noqa: BLE001
            pass
        finally:
            try:
                os.remove(lock)
            except OSError:
                pass
    else:
        t0 = time.time()
        while os.path.exists(lock) and time.time() - t0 < 180:
            time.sleep(2)
    # a failed refresh still leaves the last good list, for six hours
    got = _read_tracks(6 * 3600)
    return got or []


def storm_centers(valid_dt, now=None):
    """[(lat, lon, search_km)] of every live system at `valid_dt`, off its
    official forecast; [] when there are none or the feeds are down (the map
    then draws raw, as it always did)."""
    from datetime import datetime, timezone
    try:
        tracks = _load_tracks()
    except Exception:                                     # noqa: BLE001
        return []
    if valid_dt is None:
        valid_dt = now or datetime.now(timezone.utc)
    if valid_dt.tzinfo is None:
        valid_dt = valid_dt.replace(tzinfo=timezone.utc)
    out = []
    for t in tracks:
        tau = np.asarray(t["tau"], dtype="float64")
        la = np.asarray(t["lat"], dtype="float64")
        lo = np.degrees(np.unwrap(np.radians(np.asarray(t["lon"], dtype="float64"))))
        ok = np.isfinite(la) & np.isfinite(lo)
        if not ok.any():
            continue
        tau, la, lo = tau[ok], la[ok], lo[ok]
        if t["init"]:
            lead = (valid_dt - datetime.fromisoformat(t["init"])).total_seconds() / 3600.0
        else:
            lead = ((valid_dt - (now or datetime.now(timezone.utc)))
                    .total_seconds() / 3600.0)
        # an hour before the first fix or past the last forecast point has
        # no position we can stand behind; 12 h either side of a lone fix
        if lead < tau[0] - 12.0 or lead > tau[-1] + (12.0 if tau.size == 1 else 0.0):
            continue
        a = float(np.interp(lead, tau, la))
        o = float(np.interp(lead, tau, lo))
        o = ((o + 180.0) % 360.0) - 180.0
        out.append((a, o, 250.0 + SEARCH_KM_PER_H * abs(lead)))
    return out


if __name__ == "__main__":
    # _load_tracks' subprocess: `python3 fb_tc_vortex.py --refresh-tracks`
    import os as _os, sys as _sys
    _fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
    while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
        _fb_root = _os.path.dirname(_fb_root)
    if _fb_root not in _sys.path:
        _sys.path.insert(0, _fb_root)
    import fb_sources as _fb_sources
    _fb_sources.install()
    if "--refresh-tracks" in _sys.argv:
        _t = _refresh_tracks()
        print(f"{len(_t)} system(s): " + ", ".join(x["id"] for x in _t))
