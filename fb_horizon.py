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
The elevations come from fb_terrain — AWS's open Terrarium tiles, about
117 m at the zoom this asks for, merged from SRTM, NED and Copernicus. It
sees distant mountains, the big ridges, the shape of a valley, the hill
behind the house and the sea horizon with its dip. What it does not see is
anything smaller than a city block: not the tree line, not a building.

fb_topo's ETOPO 2022 remains the FALLBACK for an offline session or a spot
the tiles will not cover, and it is a different instrument: 60 arc-seconds,
1.8 km, which does not average a summit but dilutes one. Against their real
heights it gives Mount Kaala 752 m instead of 1220, Mount Mitchell 1791
instead of 2037, Mount Evans 4040 instead of 4348. A profile carries the
name of whichever it used, because those two are not the same claim.

Sampling every 1 degree of azimuth is what the SKY can show rather than what
the ground has: at 100 km a degree is 1.7 km of ridge, and a body half a
degree wide cannot be blocked by anything narrower than itself. Close in it
is much finer than the terrain -- a degree at 2 km is 35 m, one cell.

ON THE FINE GRID THE REMAINING ERROR IS TENS OF METRES, measured the same
way: Mount Evans 4332 against 4348, Mount Mitchell 2034 against 2037, Mount
Kaala 1226 against 1220, Death Valley -84 against -85. Forty metres at
ninety kilometres is 0.025 degrees, a twentieth of the Moon, and below
anything the page can draw. On the ETOPO fallback the error is ten times
that and always downward -- a body it says will clear a ridge may not.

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

# How finely to march outward. 250 m is about two cells of the fine grid --
# fine enough that a ridge cannot hide between two samples, and the whole
# profile is 216,000 bilinear lookups, which numpy still does in a blink. It
# matters most CLOSE IN, where a kilometre step could walk straight over the
# hill that actually blocks the view.
MARCH_KM = 0.25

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
    # THE FINE GRID FIRST. fb_terrain's tiles are ~117 m and land within
    # tens of metres of a real summit; ETOPO is 1.8 km and loses hundreds.
    # The coarse one stays as the fallback rather than the default, because
    # a horizon is worth drawing from it and not worth trusting from it.
    sample = None
    source = None
    try:
        import fb_terrain
        grid = fb_terrain.get_grid(lat, lon, radius_km)
        if grid is not None:
            sample = grid.sample
            source = ("AWS Terrarium (SRTM/NED/Copernicus), ~%.0f m"
                      % grid.res_m)
    except Exception as e:                                     # noqa: BLE001
        logger.info("horizon: no fine terrain (%s)", e)

    if sample is None:
        try:
            import fb_topo
        except Exception as e:                                 # noqa: BLE001
            logger.info("horizon: fb_topo unavailable (%s)", e)
            return None
        ext = _extent(lat, lon, radius_km)
        try:
            dem = fb_topo.get_dem(ext)
        except Exception as e:                                 # noqa: BLE001
            logger.warning("horizon: DEM fetch failed (%s)", e)
            return None
        if dem is None or dem.ndim != 2 or min(dem.shape) < 4:
            logger.info("horizon: no usable DEM for %.3f, %.3f", lat, lon)
            return None
        sample = lambda la, lo: _sample(dem, ext, la, lo)       # noqa: E731
        source = "ETOPO 2022 (NOAA NCEI), ~60\u2033"

    az = np.arange(0.0, 360.0, step_deg)
    dist = np.arange(march_km, radius_km + march_km * 0.5, march_km)
    plat, plon = _destination(lat, lon, az, dist)
    ground = sample(plat, plon)

    # The observer stands on the ground the DEM gives, not at sea level --
    # reading a mountain profile against zero would put every summit above
    # the eye.
    obs = float(sample(np.array([lat]), np.array([lon]))[0]) + eye_m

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
        "source": source,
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
