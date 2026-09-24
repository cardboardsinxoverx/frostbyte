"""fb_nexrad_glm.py -- GLM lightning on the NEXRAD pane.

The satellite map has worn GLM flashes since the products did; the radar
pane had none, and a storm on N0B with no lightning on it is half the
picture (Evan, 2026-09-24). So the pane lays them on live, the way it lays on
warning boxes and town names: over the frame, at their own size, never baked
into the PNG. Flipping the switch costs a fetch, not a re-render of the loop,
and a catch-up's newer granules reach every scan already up.

The flashes come through sector_map's GLM road -- one listing across the
loop's span, only the granules a frame draws from, each granule read off the
network once and kept on disk (sector_map._glm_granule_flashes) -- so a
bird's granules fetched for the satellite map are not fetched again here.

Placement: each overlay frame says where its ground is (radar_nexrad
._frame_geo: the azimuthal-equidistant projection and the affine from its
meters to frame pixels). Flashes are projected once per pool and site; a
frame takes the ones in the WINDOW_S ending at its own scan time.

No Qt of its own: the viewer fetches off the GUI thread (sector_map is
already loaded in that process), fb_nexrad_view paints.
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
import datetime as _dt
import math
import sys
import threading

# The products' window (sat.GLM_WINDOW_SEC): five minutes of flashes up to
# each scan -- about one precipitation-mode volume, so a loop shows every
# flash once and a scan wears what fell while it was being swept.
WINDOW_S = 300.0
AGE_BIN_S = 5.0                   # sat.GLM_AGE_BIN_SEC: no shimmer between frames
_GRANULE_S = 20.0

# The Lightning Mappers and where they sit. GLM sees to about 54 degrees of
# latitude and a little over 60 of longitude from its subpoint; a site past
# that (Alaska's interior, Guam, the Korean and Japanese DoD radars) would
# spend a loop's worth of granules on flashes that cannot be there.
_BIRDS = (("goes-east", -75.2), ("goes-west", -137.2))
_MAX_LAT = 57.0
_MAX_DLON = 62.0


def bird_for(lat, lon):
    """The GOES bird whose GLM covers a site ("goes-east"/"goes-west", as
    sector_map._glm_bird_name reads them), or None where neither does."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > _MAX_LAT:
        return None
    best, dist = None, None
    for name, sub in _BIRDS:
        d = abs((lon - sub + 180.0) % 360.0 - 180.0)
        if dist is None or d < dist:
            best, dist = name, d
    return best if dist is not None and dist <= _MAX_DLON else None


def parse_valid(valid_iso):
    """A PANEL_FRAME valid time as an aware UTC datetime, or None."""
    if not valid_iso:
        return None
    try:
        t = _dt.datetime.fromisoformat(str(valid_iso).replace("Z", "+00:00"))
    except ValueError:
        return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t.astimezone(_dt.timezone.utc)


def fetch(geo, times, keep_going=None):
    """Every flash the loop's frames will draw, for the site in `geo`:
    {"lon", "lat", "time", "bird"}, or None (no bird sees it, nothing came
    back, or the fetch was superseded). Blocking: call off the GUI thread.
    An empty dict-with-arrays is a quiet loop, not a failure."""
    import numpy as np
    if not geo or not times:
        return None
    lat, lon = (geo.get("site") or (None, None))[:2]
    bird = bird_for(lat, lon)
    if bird is None:
        return None
    lo0, lo1, la0, la1 = (float(v) for v in geo["ll"])
    pad = 0.25
    extent = [lo0 - pad, lo1 + pad, la0 - pad, la1 + pad]
    when = sorted(t for t in times if t is not None)
    if not when:
        return None
    import sector_map as SM
    # Enough budget that every frame keeps the full window: the loop's own
    # span in granules, and a little over.
    budget = len(when) * (int(WINDOW_S / _GRANULE_S) + 1)
    try:
        got, _win = SM.fetch_glm_flashes_loop(
            bird, when, extent, window_s=WINDOW_S, budget=budget,
            keep_going=keep_going)
    except Exception as e:                                   # noqa: BLE001
        print(f"[nexrad_glm] GLM unavailable ({type(e).__name__}: {e})",
              file=sys.stderr)
        return None
    if keep_going is not None:
        try:
            if not keep_going():
                return None
        except Exception:                                    # noqa: BLE001
            pass
    if got is None:
        got = {"lon": np.zeros(0), "lat": np.zeros(0),
               "time": np.zeros(0, "datetime64[ns]")}
    got["bird"] = bird
    got["_proj"] = {}
    got["_lock"] = threading.Lock()
    return got


def _transformer(proj4):
    from pyproj import CRS, Transformer
    return Transformer.from_crs("EPSG:4326", CRS.from_proj4(proj4),
                                always_xy=True)


def _projected(pool, proj4):
    """The pool's flashes in the frame projection's meters, once per site."""
    import numpy as np
    cache, lock = pool.get("_proj"), pool.get("_lock")
    if cache is None or lock is None:
        cache, lock = {}, threading.Lock()
        pool["_proj"], pool["_lock"] = cache, lock
    with lock:
        hit = cache.get(proj4)
        if hit is None:
            lon = np.asarray(pool["lon"], dtype=float)
            lat = np.asarray(pool["lat"], dtype=float)
            if lon.size:
                X, Y = _transformer(proj4).transform(lon, lat)
                X, Y = np.asarray(X, float), np.asarray(Y, float)
            else:
                X, Y = np.zeros(0), np.zeros(0)
            hit = cache[proj4] = (X, Y)
        return hit


def frame_flashes(pool, geo, end_dt, window_s=WINDOW_S):
    """The flashes one frame wears: those in [end_dt - window, end_dt], in
    that frame's pixels -- {"x", "y", "rec" (0 oldest .. 1 newest, binned),
    "t" (datetime64), "window"} -- or None when there are none (or nothing
    to place them by)."""
    import numpy as np
    if not pool or not geo or end_dt is None or not geo.get("proj4"):
        return None
    t = np.asarray(pool.get("time"))
    if not t.size:
        return None
    end = np.datetime64(
        end_dt.astimezone(_dt.timezone.utc).replace(tzinfo=None), "ns")
    age = (end - t) / np.timedelta64(1, "s")
    keep = (age >= 0) & (age <= window_s)
    if not np.any(keep):
        return None
    X, Y = _projected(pool, geo["proj4"])
    a0, a1, a2, a3 = (float(v) for v in geo["a"])
    x = a0 + a1 * X[keep]
    y = a2 + a3 * Y[keep]
    age = age[keep]
    binned = np.floor(age / AGE_BIN_S) * AGE_BIN_S
    rec = 1.0 - np.clip(binned / max(window_s, 1.0), 0.0, 1.0)
    return {"x": x, "y": y, "rec": rec, "t": t[keep],
            "window": float(window_s)}
