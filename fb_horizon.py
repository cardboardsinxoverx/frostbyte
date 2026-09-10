#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_horizon.py — the skyline a spot on the ground actually has.

WHAT THIS IS FOR
----------------
Every sky view in this suite draws the ground as a line at altitude zero.
That is right for a chart and wrong for a picture of standing outside: the
question people take a sky view to is not "where is the Moon" but "will the
Moon clear that ridge", and a flat horizon cannot answer it. From a valley
floor the answer is often no for hours after the almanac says moonrise.

So this walks a DEM outward from one spot and returns, for each azimuth, the
elevation angle of the highest terrain along that bearing. The sky view draws
that instead of the line, and rise and set become facts about where you are
standing rather than about a mathematical horizon nobody has.

WHAT IT IS HONEST ABOUT
-----------------------
The DEM is fb_topo's ETOPO 2022, about 60 arc-seconds — roughly 1.8 km on the
ground. That resolution decides what this can and cannot see:

    IT SEES     distant mountains, the big ridges, the shape of a valley,
                the sea horizon and its dip from height.
    IT DOES NOT the tree line, the hill behind the house, a building, or
                anything nearer than a couple of kilometres. A 30 m DEM
                (SRTM, Copernicus) would; that is a different data source
                and not one this repo carries.

Sampling every 1 degree of azimuth is matched to that and not a shortcut: at
100 km a degree IS 1.7 km, which is one ETOPO cell. Finer azimuth steps would
interpolate detail the elevations do not contain.

AND IT RUNS LOW, which is the caveat that matters when someone acts on it.
A 1.8 km grid does not average a summit, it dilutes one: measured against
their real heights, Mount Kaala comes out 752 m instead of 1220, Mount
Mitchell 1791 instead of 2037, Haleakala 2871 instead of 3055. Broad domes
survive (Mauna Loa lands within 500 m of its true position and height); sharp
peaks lose a fifth to a third. So a body this profile says will clear a ridge
may not, and the error is always in that direction. It answers "is there a
mountain that way, and roughly how high" honestly, and "exactly when will it
clear" optimistically.

CURVATURE AND REFRACTION ARE NOT OPTIONAL. Past about ten kilometres the
Earth falling away matters more than the terrain rising: at 100 km the drop
is 670 m, which is most of a mountain. Air bends light back down over the
same distance and buys some of it back, and the standard optical allowance
for that is an effective Earth radius of 7/6 the real one. Leave both out and
a hundred-kilometre range reads 0.4 degrees too high, which is most of the
Moon.

    import fb_horizon
    prof = fb_horizon.skyline(34.12, -84.85)     # {"az": [...], "alt": [...]}
"""

import logging
import math

import numpy as np

logger = logging.getLogger(__name__)

# How far out to look. Terrain past 150 km has to be over 1.5 km tall to clear
# the curvature at all, and by 200 km over 2.7 km -- so the extra box costs a
# bigger DEM fetch to find the handful of ranges that qualify. 150 km reaches
# the Rockies from Denver and the Cascades from Seattle, which is the case
# this is for.
RADIUS_KM = 150.0

# One degree of azimuth: see the header. 360 numbers is also nothing on the
# wire, which is what lets the profile ride in the payload.
STEP_DEG = 1.0

# How finely to march outward. 1 km is half an ETOPO cell -- fine enough that
# a ridge cannot hide between two samples, coarse enough that the whole
# profile is 54,000 bilinear lookups, which numpy does in milliseconds.
MARCH_KM = 1.0

# Standing height above whatever the DEM says the ground is. Eye level, so a
# profile is what a person sees rather than what a beetle does.
EYE_M = 1.7

R_EARTH_M = 6371008.8
# Optical refraction, as an effective Earth radius. k ~ 0.13 for visible light
# in a standard atmosphere, and 1/(1 - k) is 7/6 to two figures. The same
# convention every surveying text uses, and the reason a ship's horizon is
# further away than geometry alone allows.
REFRACTION = 7.0 / 6.0
R_EFF_M = R_EARTH_M * REFRACTION


def _extent(lat, lon, radius_km):
    """A DEM box around one spot, in [w, e, s, n].

    Padded by one ETOPO cell so the outermost march samples land inside the
    grid rather than on its edge, and clamped in longitude near the poles
    where a fixed ground radius runs away with the meridians.
    """
    dlat = radius_km / 111.0 + 0.05
    coslat = max(math.cos(math.radians(lat)), 0.05)
    dlon = min(radius_km / 111.0 / coslat + 0.05, 60.0)
    s = max(-89.9, lat - dlat)
    n = min(89.9, lat + dlat)
    return [lon - dlon, lon + dlon, s, n]


def _sample(dem, extent, lats, lons):
    """Bilinear elevation at (lats, lons) from a DEM whose row 0 is north."""
    w, e, s, n = extent
    h, wpx = dem.shape[:2]
    # fractional pixel coordinates; row 0 is the NORTH edge
    fy = (n - lats) / (n - s) * (h - 1)
    fx = (lons - w) / (e - w) * (wpx - 1)
    fy = np.clip(fy, 0, h - 1.001)
    fx = np.clip(fx, 0, wpx - 1.001)
    y0 = fy.astype(int)
    x0 = fx.astype(int)
    ty = (fy - y0)
    tx = (fx - x0)
    d00 = dem[y0, x0]
    d01 = dem[y0, x0 + 1]
    d10 = dem[y0 + 1, x0]
    d11 = dem[y0 + 1, x0 + 1]
    return ((d00 * (1 - tx) + d01 * tx) * (1 - ty)
            + (d10 * (1 - tx) + d11 * tx) * ty)


def _destination(lat, lon, az_deg, dist_km):
    """Great-circle destinations: (lat, lon) arrays for every (azimuth,
    distance) pair. Spherical rather than flat -- at 150 km a flat-earth
    step is a kilometre out in the wrong direction, which at these azimuth
    steps is a whole cell."""
    ang = dist_km[None, :] * 1000.0 / R_EARTH_M          # angular distance
    lat1 = math.radians(lat)
    az = np.radians(az_deg)[:, None]
    sin_l1, cos_l1 = math.sin(lat1), math.cos(lat1)
    sin_a, cos_a = np.sin(ang), np.cos(ang)
    lat2 = np.arcsin(sin_l1 * cos_a + cos_l1 * sin_a * np.cos(az))
    lon2 = math.radians(lon) + np.arctan2(
        np.sin(az) * sin_a * cos_l1, cos_a - sin_l1 * np.sin(lat2))
    return np.degrees(lat2), (np.degrees(lon2) + 180.0) % 360.0 - 180.0


def skyline(lat, lon, radius_km=RADIUS_KM, step_deg=STEP_DEG,
            march_km=MARCH_KM, eye_m=EYE_M):
    """The terrain skyline from (lat, lon), or None if the DEM will not come.

    Returns {"az": [...], "alt": [...], "lat", "lon", "obs_m", "radius_km",
    "source"} -- `alt` is the elevation angle in degrees of the highest
    terrain along each azimuth, and it may be NEGATIVE, which is not an
    error: from any height the horizon dips below zero, and over open water
    that dip is the only horizon there is.
    """
    try:
        import fb_topo
    except Exception as e:                                     # noqa: BLE001
        logger.info("horizon: fb_topo unavailable (%s)", e)
        return None
    ext = _extent(lat, lon, radius_km)
    try:
        dem = fb_topo.get_dem(ext)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("horizon: DEM fetch failed (%s)", e)
        return None
    if dem is None or dem.ndim != 2 or min(dem.shape) < 4:
        logger.info("horizon: no usable DEM for %.3f, %.3f", lat, lon)
        return None

    az = np.arange(0.0, 360.0, step_deg)
    dist = np.arange(march_km, radius_km + march_km * 0.5, march_km)
    plat, plon = _destination(lat, lon, az, dist)
    ground = _sample(dem, ext, plat, plon)

    # The observer stands on the DEM's own ground, not at sea level -- reading
    # a mountain profile against zero would put every summit above the eye.
    obs = float(_sample(dem, ext, np.array([lat]), np.array([lon]))[0]) + eye_m

    d_m = dist[None, :] * 1000.0
    # The Earth falling away, minus what refraction bends back. Past ten
    # kilometres this term is the one that decides the answer.
    drop = d_m * d_m / (2.0 * R_EFF_M)
    ang = np.degrees(np.arctan2(ground - obs - drop, d_m))

    alt = np.max(ang, axis=1)
    return {
        "az": [round(float(a), 2) for a in az],
        "alt": [round(float(a), 3) for a in alt],
        "lat": round(float(lat), 4),
        "lon": round(float(lon), 4),
        "obs_m": round(obs - eye_m, 1),
        "radius_km": float(radius_km),
        "source": "ETOPO 2022 (NOAA NCEI), ~60″",
    }


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _lat = float(sys.argv[1]) if len(sys.argv) > 2 else 34.1231
    _lon = float(sys.argv[2]) if len(sys.argv) > 2 else -84.8487
    _p = skyline(_lat, _lon)
    if _p is None:
        print("no profile")
        raise SystemExit(1)
    print("observer ground %.0f m · %s" % (_p["obs_m"], _p["source"]))
    _a = _p["alt"]
    print("skyline  min %+.2f  max %+.2f  mean %+.2f deg"
          % (min(_a), max(_a), sum(_a) / len(_a)))
    for _q in range(0, 360, 45):
        print("   %3d deg -> %+.2f" % (_q, _a[_q]))
