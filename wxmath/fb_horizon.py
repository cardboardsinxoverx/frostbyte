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

IT ALSO REPORTS THE WATER YOU CAN SEE. The tiles carry bathymetry, so "is
this water" is just "is this at or below sea level", and each bearing gets
the near and far elevation angles of the band of it that is VISIBLE — which
is what lets the sky view draw a coast instead of a uniform dark wedge.

Visible is the hard word. Water that is there is not water you can see: from
Los Angeles International the Pacific is three kilometres west and hidden
behind forty metres of dune, and at Half Moon Bay it is a kilometre west
behind a coastal treeline. Both are found by walking a viewshed — the same
running maximum the skyline is made of — and both correctly come back with
no water at all. What you see is also the SURFACE, which over water is sea
level and not the sea floor the tiles report; reading the profile straight
off the elevations puts the horizon on the bottom of the ocean and lets a
trench occlude the sea behind it.

Below sea level on dry land (Death Valley, the Dead Sea, the Salton basin)
reads as water, and that is a limitation to know rather than one to
special-case: the alternative is a coastline table to keep in step with the
elevations.

    import fb_horizon
    prof = fb_horizon.skyline(34.12, -84.85)     # {"az", "alt", "sea", ...}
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

# And how the NEAR FIELD is measured — see the note beside the two grids in
# skyline(). 15 km at zoom 12 is about 35 m on the ground and a few dozen
# tiles; beyond it the wide block takes over, where its cell size costs
# little because distance has already smoothed everything.
NEAR_KM = 15.0
NEAR_ZOOM = 12

# WHERE THE RIDGE BANDS ARE CUT, in km — see the note beside `ridges`. Wide
# apart and roughly logarithmic, because haze is: the difference between 1
# and 4 km is as visible as the one between 25 and 60. The last is the whole
# profile, so the farthest band is always the skyline itself.
RIDGE_KM = (1.5, 4.0, 10.0, 25.0, 60.0, RADIUS_KM)

# WHERE THE RANGE RINGS GO, in metres — see the note beside `rings`. Roughly
# a 1-2-5 ladder, because that is how distance is read. The first is the
# nearest the march can answer for.
RING_M = (2, 4, 10, 20, 50, 100, 250, 500, 1000, 2500, 5000, 10000,
          25000, 50000, 100000)

# How finely to march over the first MARCH_KM — see the note beside `dist`.
#
# TWO METRES, which is far inside a grid cell and deliberately so. Out
# there the samples are no longer independent readings; they are the local
# plane the cells interpolate to, which is exactly the right answer for
# ground a few metres from somebody's feet and the only one available. What
# it buys is the near half of the picture: below two degrees a sky view is
# all ground within fifty metres, and at 40 m steps there was nothing to
# hang on it.
NEAR_MARCH_KM = 0.002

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


_PLACES = None


def _places():
    """Natural Earth's populated places, loaded once.

    The 10 m set is 7,342 places for the whole planet, which sounds thin
    until you notice it is the RIGHT thin: these are the towns big enough
    to put a glow on somebody's horizon. A gazetteer of every hamlet would
    bury the two or three that matter.
    """
    global _PLACES
    if _PLACES is None:
        from cartopy.io import shapereader as shpreader
        path = shpreader.natural_earth(resolution="10m", category="cultural",
                                       name="populated_places")
        out = []
        for r in shpreader.Reader(path).records():
            a = r.attributes
            try:
                out.append((str(a.get("NAME") or a.get("NAMEASCII") or "?"),
                            float(a["LATITUDE"]), float(a["LONGITUDE"]),
                            int(a.get("POP_MAX") or 0)))
            except (KeyError, TypeError, ValueError):
                continue
        _PLACES = out
    return _PLACES


def _towns(lat, lon, radius_km, sample, obs, az_grid, dist, cum):
    """The towns inside the profile, where they sit and whether you see them.

    WHY THIS BELONGS WITH THE TERRAIN rather than beside it: a town is only
    worth marking if you can look at it, and that is the same viewshed
    question the water and the range rings ask. Cartersville can see
    Atlanta over fifty kilometres of low ground; from a valley floor the
    same town is a glow on a ridge and nothing else.

    Both facts travel, because they are different questions. `visible` is
    whether the LIGHTS are in line of sight. The glow over a town is not:
    it is scattered light high above it, and it clears a ridge that hides
    every street lamp under it -- which is exactly what an observer looking
    for a dark horizon needs to know.
    """
    import math as _m
    p1 = _m.radians(lat)
    out = []
    for name, tlat, tlon, pop in _places():
        # cheap box first: the great-circle work is not worth doing 7,000
        # times for places on other continents
        if abs(tlat - lat) > radius_km / 100.0:
            continue
        p2 = _m.radians(tlat)
        dl = _m.radians(tlon - lon)
        if abs(_m.cos(p1)) > 1e-9 and abs(dl) * 6371.0 * _m.cos(p1) > radius_km * 1.5:
            continue
        sd = (_m.sin((p2 - p1) / 2) ** 2
              + _m.cos(p1) * _m.cos(p2) * _m.sin(dl / 2) ** 2)
        d_km = 2 * R_EARTH_M / 1000.0 * _m.asin(min(1.0, _m.sqrt(sd)))
        if d_km > radius_km or d_km < 1e-6:
            continue
        brg = _m.degrees(_m.atan2(
            _m.sin(dl) * _m.cos(p2),
            _m.cos(p1) * _m.sin(p2) - _m.sin(p1) * _m.cos(p2) * _m.cos(dl)))
        brg = (brg + 360.0) % 360.0
        elev = float(sample(np.array([tlat]), np.array([tlon]))[0])
        d_m = d_km * 1000.0
        drop = d_m * d_m / (2.0 * R_EFF_M)
        ang = _m.degrees(_m.atan2(max(elev, 0.0) - obs - drop, d_m))
        i = int(round(brg / (az_grid[1] - az_grid[0]))) % len(az_grid)
        j = int(np.argmin(np.abs(dist - d_km)))
        out.append({
            "name": name, "pop": int(pop),
            "az": round(brg, 2), "km": round(d_km, 2),
            "alt": round(ang, 3),
            "visible": bool(ang >= cum[i, j] - 1e-9),
            # how high the skyline stands that way, so a glow knows what it
            # has to climb over
            "ridge": round(float(cum[i, -1]), 3),
        })
    out.sort(key=lambda t: t["km"])
    return out


# The named water in Natural Earth's 10 m set, and what to call it.
NE_WATER = (("physical", "rivers_lake_centerlines", "river"),
            ("physical", "lakes", "lake"))

_SHAPES = {}


def _shapes(cat, name):
    """One Natural Earth layer's geometries, loaded once."""
    key = (cat, name)
    if key not in _SHAPES:
        from cartopy.io import shapereader as shpreader
        path = shpreader.natural_earth(resolution="10m", category=cat,
                                       name=name)
        out = []
        for r in shpreader.Reader(path).records():
            g = r.geometry
            if g is None or g.is_empty:
                continue
            nm = r.attributes.get("name") or r.attributes.get("NAME")
            if not nm:
                continue                       # unnamed: nothing to label
            parts = [g] if g.geom_type in ("LineString", "Polygon") \
                else list(getattr(g, "geoms", []))
            for q in parts:
                try:
                    c = (q.exterior.coords if q.geom_type == "Polygon"
                         else q.coords)
                except (AttributeError, NotImplementedError):
                    continue
                a = np.asarray(c, dtype=float)
                if len(a):
                    out.append((str(nm), a[:, :2]))
        _SHAPES[key] = out
    return _SHAPES[key]


def _landmarks(lat, lon, radius_km, sample, obs, az_grid, cum, edges):
    """The named rivers and lakes in range: which way, and how far.

    A DIRECTION AND A DISTANCE, not a line drawn on the ground -- and that
    is a finding rather than a shortcut. Ground-level features are almost
    never in view from head height: the geometric horizon from an eye 1.7 m
    up is five kilometres, so of 525 river, lake and coast vertices within
    range of Cartersville, NONE clears the terrain in front of it; Key West
    manages 2% and Hilo 4%, all of it shoreline a kilometre or two off.
    Drawing the rest as lines would paint them over the ground that hides
    them, which is the same lie a flat horizon tells about the Moon.

    A town escapes this because its light does -- the glow is high above it
    and clears the ridge. A river has no such help, so what can honestly be
    said about it is where it lies and how far, and that is what travels.

    The 10 m set is also positioned to something like a kilometre, against
    35 m terrain and a foreground measured in metres. A bearing survives
    that; a drawn line would not.
    """
    import math as _m
    p1 = _m.radians(lat)
    best = {}
    for cat, name, kind in NE_WATER:
        for nm, arr in _shapes(cat, name):
            dlat = (arr[:, 1] - lat) * 111.19
            dlon = (arr[:, 0] - lon) * 111.19 * _m.cos(p1)
            d = np.hypot(dlat, dlon)
            i = int(np.argmin(d))
            if d[i] > radius_km:
                continue
            prev = best.get(nm)
            if prev is not None and prev[0] <= d[i]:
                continue
            best[nm] = (float(d[i]), float(arr[i, 1]), float(arr[i, 0]), kind)

    out = []
    for nm, (d_km, tlat, tlon, kind) in best.items():
        p2 = _m.radians(tlat)
        dl = _m.radians(tlon - lon)
        brg = _m.degrees(_m.atan2(
            _m.sin(dl) * _m.cos(p2),
            _m.cos(p1) * _m.sin(p2) - _m.sin(p1) * _m.cos(p2) * _m.cos(dl)))
        brg = (brg + 360.0) % 360.0
        elev = float(sample(np.array([tlat]), np.array([tlon]))[0])
        d_m = d_km * 1000.0
        ang = _m.degrees(_m.atan2(
            max(elev, 0.0) - obs - d_m * d_m / (2.0 * R_EFF_M), d_m))
        i = int(round(brg / (az_grid[1] - az_grid[0]))) % len(az_grid)
        k = int(np.searchsorted(edges, d_km, side="left")) - 1
        occ = cum[i, k] if k >= 0 else -90.0
        out.append({"name": nm, "kind": kind, "az": round(brg, 2),
                    "km": round(d_km, 2), "alt": round(ang, 3),
                    "visible": bool(ang >= occ - 1e-9)})
    out.sort(key=lambda m: m["km"])
    return out


def skyline(lat, lon, radius_km=RADIUS_KM, step_deg=STEP_DEG,
            march_km=MARCH_KM, eye_m=EYE_M):
    """The terrain skyline from (lat, lon), or None if the DEM will not come.

    Returns {"az": [...], "alt": [...], "lat", "lon", "obs_m", "radius_km",
    "source"} -- `alt` is the elevation angle in degrees of the highest
    terrain along each azimuth, and it may be NEGATIVE, which is not an
    error: from any height the horizon dips below zero, and over open water
    that dip is the only horizon there is.
    """
    # TWO GRIDS, BECAUSE DISTANCE DOES THE SMOOTHING ANYWAY.
    #
    # One block of tiles at one zoom has to be coarse enough that 150 km of
    # it fits in a reasonable number of fetches, and that coarseness lands
    # where it hurts most: near the observer, where terrain subtends the
    # largest angles and where the shoreline is. A ridge 100 km out is a
    # fraction of a degree wide whatever the cell size; the bank across the
    # road is degrees tall and lives or dies on it.
    #
    # So the near field is read at a finer zoom over a small radius -- a few
    # dozen tiles, not a few hundred -- and the far field from the wide
    # block, with the near answer winning wherever it exists. On a narrow
    # island the difference is not subtle: over Key West the wide block's
    # zoom reports ground at 24 m where the fine one says 4.6, because a
    # tile pyramid's low zooms come from their own coarse sources rather
    # than from averaging the good ones.
    #
    # The seam is real but small: a step of a few metres at the near
    # radius is a few hundredths of a degree, and the profile takes the
    # maximum along a whole ray rather than reading off the seam.
    sample = None
    source = None
    near = None
    try:
        import fb_terrain
        grid = fb_terrain.get_grid(lat, lon, radius_km)
        try:
            near = fb_terrain.get_grid(lat, lon, NEAR_KM, zoom=NEAR_ZOOM)
        except Exception as e:                                 # noqa: BLE001
            logger.info("horizon: no near terrain (%s)", e)
        if grid is not None:
            def _two_tier(la, lo, _g=grid, _n=near):
                v = _g.sample(la, lo)
                if _n is None:
                    return v
                inside = _n.covers(la, lo)
                return np.where(inside, _n.sample(la, lo), v)
            sample = _two_tier
            source = ("AWS Terrarium (SRTM/NED/Copernicus), ~%.0f m"
                      % (near.res_m if near is not None else grid.res_m))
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
    # RANGE RESOLUTION MATTERS NEAR THE OBSERVER exactly as cell resolution
    # does, and for the same reason: from two metres up, everything below
    # about half a degree is inside the first quarter kilometre. Marching
    # from 250 m out left that whole span unsampled, so a bearing whose
    # nearest sample was wet could only be called water-at-your-feet -- and
    # at Key West that drew the lower half of the frame as one flat slab of
    # sea on every such bearing, with a knife edge where the next bearing
    # said otherwise. The tiles have plenty to say in there: on that
    # bearing the ground is +0.5 m out to 80 m and only goes wet past 120,
    # which is a shoreline a hundred metres off rather than underfoot.
    #
    # Forty metres is about one cell of the near grid, so this asks for what
    # the data actually holds and no more. Five extra samples a bearing.
    dist = np.concatenate([
        np.arange(NEAR_MARCH_KM, march_km - NEAR_MARCH_KM * 0.5,
                  NEAR_MARCH_KM),
        np.arange(march_km, radius_km + march_km * 0.5, march_km)])
    plat, plon = _destination(lat, lon, az, dist)
    ground = sample(plat, plon)

    # The observer stands on the ground the DEM gives, not at sea level --
    # reading a mountain profile against zero would put every summit above
    # the eye.
    # THE OBSERVER'S OWN GROUND GETS ITS OWN LOOKUP, at the finest zoom
    # rather than off the 150-km grid.
    #
    # It is the one elevation on this page that is not just another sample:
    # it sets the horizon dip and it is the numerator of every depression
    # angle below it, so an error there tilts the whole profile. And it is
    # exactly where the coarse grid is least trustworthy -- a tile pyramid's
    # low zooms are built from their own coarse sources, and over a narrow
    # island they are not merely blurred but wrong. Measured at Key West,
    # zoom 10 reports the field at 20.7 m; zooms 12 and 13 agree on 0.5 m,
    # and the island's true high point is about 5 m. Twenty metres of eye
    # height puts the sea horizon 0.14 degrees down instead of 0.04 and
    # multiplies every depression angle to the shoreline tenfold.
    #
    # A couple of kilometres at zoom 13 is a handful of tiles and one more
    # cached fetch, which is a small price for the number everything else
    # is measured against.
    # FROM THE SAME SAMPLER THE MARCH USES, which matters more than getting
    # the finest possible number. The observer's height is subtracted from
    # every sample along every ray, so a metre of disagreement between the
    # grid that answered for the eye and the grid that answers for the
    # ground becomes a metre of phantom terrain -- and five metres out,
    # a metre is three degrees. It used to come off its own zoom-13 lookup,
    # which was safe only while the march started 40 m away; closer in, that
    # mismatch would have drawn a wall around the observer's feet.
    #
    # Nothing is lost by dropping it: the reason it existed was that the
    # WIDE grid is untrustworthy over small features, and the near grid the
    # merged sampler uses is not. At Key West zoom 10 reports the field at
    # 20.7 m and zoom 12 says 0.5, which is the same answer zoom 13 gives.
    obs_ground = float(sample(np.array([lat]), np.array([lon]))[0])
    # Standing ON the water rather than under it, if the DEM puts this spot
    # below sea level. A pier, a boat, or just a coastal coordinate that
    # lands a cell offshore -- none of them mean an eye four metres down.
    obs = max(obs_ground, 0.0) + eye_m

    d_m = dist[None, :] * 1000.0
    # The Earth falling away, minus what refraction bends back. Past ten
    # kilometres this term is the one that decides the answer.
    drop = d_m * d_m / (2.0 * R_EFF_M)

    # WHAT YOU SEE IS THE SURFACE, and over water that is sea level, not the
    # seabed the tiles report. Bathymetry is the depth UNDER something you
    # are looking at; reading the profile straight off `ground` puts the
    # horizon on the bottom of the ocean.
    #
    # It got both answers wrong, and not subtly. The skyline over open water
    # came out at twice its true dip, because a seabed 15 m down subtends
    # twice the angle the surface above it does. And the viewshed --
    # "is anything nearer higher than this?" -- had a two-metre dip in the
    # seafloor OCCLUDE the sea beyond it, which at Ocean Beach broke the
    # Pacific into alternating bearings of water-at-your-feet and
    # water-two-kilometres-out, drawn as a comb of black wedges through the
    # surf. A deeper patch of seabed hides nothing.
    surf = np.maximum(ground, 0.0)
    ang = np.degrees(np.arctan2(surf - obs - drop, d_m))

    # THE SKYLINE, AND HOW FAR AWAY IT IS. The range is not a curiosity: it
    # is what lets the sky view draw aerial perspective, which is most of
    # what makes a real horizon look real. A ridge eighty kilometres off is
    # pale blue and one two kilometres off is black, and without the
    # distance they are the same silhouette.
    sky_i = np.argmax(ang, axis=1)
    rows0 = np.arange(len(az))
    alt = ang[rows0, sky_i]
    rng_km = dist[sky_i]

    # THE RIDGES BEHIND THE RIDGE.
    #
    # One silhouette says the whole landscape is at one distance, and the
    # thing a real range actually looks like is ranks of it -- a near crest
    # nearly black, the one behind it grey, the one behind that barely
    # separable from the sky. That is not decoration; it is the terrain the
    # ray already walked past on its way to the summit, and throwing it
    # away was throwing away the entire middle distance.
    #
    # The visible outline of everything within some distance is the running
    # maximum of the angles up to it, so each band edge is one column of
    # that cumulative maximum. They nest by construction: a nearer envelope
    # can never poke through a farther one, which is what lets the page
    # paint them back to front and get the occlusion right for free. The
    # last is the skyline itself.
    # WHERE THE MARCH RUNS OFF THE EDGE STILL OVER WATER.
    #
    # The profile stops at RADIUS_KM, and from anything high that is short
    # of the horizon: from Mauna Kea the sea horizon is 250 km away and this
    # reaches 150, so the outermost sample is still falling and gets read as
    # the skyline. Measured there, 195 of 360 bearings came out 0.255
    # degrees too low -- half the width of the Moon, on the view somebody
    # climbed a mountain for.
    #
    # Over water there is nothing to fetch. The horizon from height h is
    # -sqrt(2h/R) and that is a geometric fact, so where a ray is still
    # descending at the cut AND still over sea when it gets there, the
    # answer is simply that. It is NOT applied over land: the plains east
    # of Pikes Peak sit 1500 m up and their horizon is higher than the sea's,
    # so flooring those would invent a skyline rather than finish one.
    sea_dip = -math.degrees(math.sqrt(2.0 * max(obs, 0.0) / R_EFF_M))
    # Ending over water is the whole test. Requiring the ray to be still
    # RISING at the cut as well was too strict: looking south off Mauna Kea
    # the saddle 32 km out is the highest thing the march finds, and the
    # march then runs out over open Pacific -- so the sea horizon beyond it
    # is higher than the saddle, and the saddle is not the skyline.
    runs_off = ground[:, -1] <= 0.0
    alt = np.where(runs_off, np.maximum(alt, sea_dip), alt)
    rng_km = np.where(runs_off & (alt <= sea_dip + 1e-9),
                      math.sqrt(2.0 * max(obs, 0.0) * R_EFF_M) / 1000.0, rng_km)

    cm = np.maximum.accumulate(ang, axis=1)
    cm[:, -1] = np.maximum(cm[:, -1], alt)      # the bands end where alt does
    ridges = []
    for edge in RIDGE_KM:
        j = int(np.searchsorted(dist, min(edge, radius_km), side="right")) - 1
        ridges.append(cm[:, max(0, min(j, ang.shape[1] - 1))])

    # HOW FAR AWAY THE GROUND IS, as lines on it.
    #
    # Below about two degrees a sky view is ground within fifty metres of
    # somebody's feet, and no elevation model describes that -- 35 m cells
    # have nothing to say about the grass. So the foreground cannot be given
    # texture honestly. What it CAN be given is the one thing the profile
    # genuinely knows: range. The page already rules altitude and azimuth
    # across the sky and stops dead at the horizon; these are the same
    # furniture for the half below it, and they answer the question the
    # terrain view exists for -- how far off is that ridge.
    #
    # Taken from the profile rather than from flat-earth trigonometry, so a
    # ring bends over a rise and bunches up against a slope instead of
    # lying across it. NULL where that distance is hidden behind something
    # nearer: a ring is only drawn on ground you can actually see, which is
    # the same viewshed the water uses.
    rings, ring_at = [], []
    for m in RING_M:
        if m / 1000.0 > radius_km:
            break
        # the NEAREST sample, and then the distance that sample actually
        # sits at travels with it. Asking for 3 m off a 2 m march gets you
        # the 4 m sample, and a ring labelled 3 m drawn at 4 m is a wrong
        # answer to the only question these exist to answer.
        j = int(np.argmin(np.abs(dist - m / 1000.0)))
        col = ang[:, j]
        rings.append(np.where(col >= cm[:, j] - 1e-9, col, np.nan))
        ring_at.append(float(dist[j]) * 1000.0)

    # WHERE THE WATER IS, along each bearing -- and whether you can SEE it.
    #
    # The tiles carry bathymetry, so "is this water" is just "is this at or
    # below sea level" -- the same test that reads Death Valley as -85 m, and
    # the reason that basin is a nuisance rather than a bug: it is 86 m of
    # dry land this will call water. Somewhere to be honest about rather than
    # to special-case, because the alternative is a coastline table.
    #
    # BUT BEING THERE IS NOT BEING VISIBLE, and that is the whole difficulty.
    # The first cut reported the nearest wet sample and let the page fill
    # from it up to the skyline. At Half Moon Bay that draws the Pacific
    # ABOVE a coastal treeline: the airport is at 13 m, the DEM finds 42 m of
    # canopy 500 m west, and the sea beyond it is at -0.8 degrees while the
    # trees are at +3.2. You cannot see water through a hill, and a fill
    # bounded by the skyline cannot know that.
    #
    # So this is a viewshed along the ray, which is the same cumulative
    # maximum the skyline is already made of: a sample is visible when it
    # rises above everything nearer than it. Water is the visible wet
    # samples, and the pair that travels is the elevation angle of the near
    # and far edges of that band. Angles inside a visible run increase by
    # construction, so the pair is always ordered.
    #
    # THE OUTERMOST RUN, when there is more than one -- the sea past the
    # spit rather than the lagoon in front of it. Reporting the whole span
    # from first to last would paint the spit as water; reporting the
    # nearest run would hide the ocean behind a puddle. The outermost never
    # claims water where there is land.
    #
    # What travels is ANGLE rather than distance because the page draws
    # angles, and because the mapping between them is the steepest thing
    # here: at eye height a shoreline 100 m off sits a degree below the
    # horizon and one 10 m off sits ten degrees below it.
    nd = ang.shape[1]
    rows = np.arange(len(az))
    idx = np.arange(nd)[None, :]
    # the highest thing STRICTLY NEARER than each sample
    prev = np.maximum.accumulate(
        np.concatenate([np.full((len(az), 1), -np.inf), ang[:, :-1]], axis=1),
        axis=1)
    vis_wet = (ground <= 0.0) & (ang > prev)
    has = vis_wet.any(axis=1)
    # the last visible-wet sample, and the start of the run it belongs to:
    # the most recent index that was NOT visible wet, plus one
    last = (nd - 1) - np.argmax(vis_wet[:, ::-1], axis=1)
    prev_gap = np.maximum.accumulate(np.where(vis_wet, -1, idx), axis=1)
    # clamped because a bearing with no visible water at all runs `start`
    # off the end; `has` discards those rows, but np.where indexes first
    start = np.minimum(prev_gap[rows, last] + 1, nd - 1)
    sea = np.where(has, ang[rows, start], np.nan)
    sea_far = np.where(has, ang[rows, last], np.nan)
    # THE SHORELINE SITS BETWEEN TWO SAMPLES, so read where it actually is
    # rather than snapping to the nearer one.
    #
    # The near edge is the steepest thing on this page -- at eye height the
    # angle to the water goes as 1/distance -- so quantising it to the march
    # step is not a small error in the picture even when it is a small one
    # on the ground. At Ocean Beach the whole seventy degrees of a sunset
    # frame took just three values, 120, 160 and 200 m, and the shoreline
    # drew as a staircase with twenty-degree treads.
    #
    # Where the last dry sample is followed by a wet one the surface crosses
    # zero between them; linear interpolation of the two elevations says
    # where, and the angle follows from that distance. Only when there is
    # genuinely a shoreline there: a run that begins because the view OPENS
    # UP -- water that was hidden behind something nearer -- has no crossing
    # to find, and keeps the sample's own angle.
    prev_i = np.maximum(start - 1, 0)
    g_prev = ground[rows, prev_i]
    dry_before = has & (start > 0) & (g_prev > 0.0)
    denom = g_prev - ground[rows, start]
    # np.where evaluates both arms, so the division has to be guarded rather
    # than selected after the fact -- a flat pair divides by zero
    frac = np.zeros_like(g_prev)
    np.divide(g_prev, denom, out=frac, where=np.abs(denom) > 1e-9)
    frac = np.clip(frac, 0.0, 1.0)
    d_prev, d_at = d_m[0, prev_i], d_m[0, start]
    d_cross = d_prev + frac * (d_at - d_prev)
    ang_cross = np.degrees(np.arctan2(
        -obs - d_cross * d_cross / (2.0 * R_EFF_M), d_cross))
    sea = np.where(dry_before, ang_cross, sea)

    # IF THAT RUN STARTS AT THE FIRST SAMPLE the water reaches the observer,
    # and there is no crossing to interpolate because there is no dry sample
    # in front of it. Forty metres is as close as the elevations can be
    # asked, so this is the one case left where the answer is a choice
    # rather than a reading -- and at forty metres the choice is between a
    # pier and a wedge of land under somebody standing on one.
    sea = np.where(has & (start == 0), -90.0, sea)

    try:
        towns = _towns(lat, lon, radius_km, sample, obs, az, dist, cm)
    except Exception as e:                                     # noqa: BLE001
        logger.info("horizon: no populated places (%s)", e)
        towns = []

    try:
        ridge_cm = np.stack(ridges, axis=1)     # (az, band)
        marks = _landmarks(lat, lon, radius_km, sample, obs, az, ridge_cm,
                           RIDGE_KM)
    except Exception as e:                                     # noqa: BLE001
        logger.info("horizon: no named water (%s)", e)
        marks = []

    return {
        "az": [round(float(a), 2) for a in az],
        "alt": [round(float(a), 3) for a in alt],
        # how far off the skyline stands, per bearing, in km
        "range_km": [round(float(v), 2) for v in rng_km],
        # nested silhouettes, nearest band first; the last IS `alt`
        "ridges": [[round(float(v), 3) for v in band] for band in ridges],
        "ridge_km": [float(v) for v in RIDGE_KM],
        # range rings on the ground; None where that distance is hidden
        "rings": [[None if not np.isfinite(v) else round(float(v), 3)
                   for v in band] for band in rings],
        "ring_m": [round(v, 1) for v in ring_at],
        # the towns in range: where they are, and whether you can see them
        "towns": towns,
        # named rivers and lakes: a bearing and a range, because that is
        # all that can honestly be said about ground you cannot see
        "landmarks": marks,
        # The visible water band: near edge and far edge, in degrees.
        # None on a bearing with no water in sight -- either because there
        # is none or because something nearer hides it.
        "sea": [None if not np.isfinite(v) else round(float(v), 3)
                for v in sea],
        "sea_far": [None if not np.isfinite(v) else round(float(v), 3)
                    for v in sea_far],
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
