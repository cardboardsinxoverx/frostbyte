"""Statistics and terrain derivatives computed on an elevation grid.

Canonical copy for both bathymetry frontends — see fb_bathy_sources. The colour
ramps at the bottom are the single definition of what a depth looks like in this
suite: the product script, the browser overlay and the reading guide's figures
all import them from here, never copy them, so the guide cannot drift from the
tool.

Everything here takes the (array, transform) pair produced by
fb_bathy_sources.fetch_grid: float32 elevation in metres, NaN for nodata, north-up so
row 0 is the northern edge.

Two things that are easy to get wrong and are handled explicitly:

  * Cell width in metres depends on latitude (a degree of longitude shrinks by
    cos(lat)), so dx is computed per row rather than once for the grid. Slope
    and area both depend on this; using a single dx biases results away from
    the equator.

  * Row index increases southward, so d/drow is the negative of d/dnorth.
    Aspect is reported as a downslope azimuth, clockwise from true north.
"""

from __future__ import annotations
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

import numpy as np

M_PER_DEG_LAT = 110_540.0  # local meridional scale, adequate over small boxes
M_PER_DEG_LON = 111_320.0  # at the equator; scaled by cos(lat) per row


def _lat_rows(transform, height: int) -> np.ndarray:
    """Latitude at the centre of each row."""
    # transform maps (col, row) -> (lon, lat); f is the top edge, e is negative.
    top = transform.f
    dy = transform.e  # negative for a north-up raster
    return top + (np.arange(height) + 0.5) * dy


def _cell_metres(transform, shape) -> tuple[np.ndarray, float]:
    """(dx per row, dy) in metres."""
    height, _ = shape
    lats = _lat_rows(transform, height)
    dx_deg = abs(transform.a)
    dy_deg = abs(transform.e)
    dx = dx_deg * M_PER_DEG_LON * np.clip(np.cos(np.radians(lats)), 0.01, None)
    dy = dy_deg * M_PER_DEG_LAT
    return dx, dy


def cell_areas(transform, shape) -> np.ndarray:
    """Ground area of each cell, m^2, as a column vector broadcastable to the grid."""
    dx, dy = _cell_metres(transform, shape)
    return (dx * dy).reshape(-1, 1)


# --------------------------------------------------------------------------
# derivatives
# --------------------------------------------------------------------------


def _horn_gradients(arr: np.ndarray, dx: np.ndarray, dy: float):
    """Horn's 3x3 finite difference, as used by GDAL and ArcGIS.

    Returns (dz_deast, dz_dnorth) in metres per metre. NaN cells are filled by
    edge replication for the convolution, then masked out of the result, so a
    hole in the data cannot leak a fabricated slope into its neighbours.
    """
    mask = np.isnan(arr)
    filled = arr.copy()
    if mask.any():
        # Nearest-value fill so the stencil has something finite to chew on.
        from scipy.ndimage import distance_transform_edt

        idx = distance_transform_edt(mask, return_distances=False, return_indices=True)
        filled = filled[tuple(idx)]

    p = np.pad(filled, 1, mode="edge")
    z1, z2, z3 = p[:-2, :-2], p[:-2, 1:-1], p[:-2, 2:]  # northern row
    z4, z6 = p[1:-1, :-2], p[1:-1, 2:]
    z7, z8, z9 = p[2:, :-2], p[2:, 1:-1], p[2:, 2:]  # southern row

    dz_dcol = ((z3 + 2 * z6 + z9) - (z1 + 2 * z4 + z7)) / (8.0 * dx.reshape(-1, 1))
    dz_drow = ((z7 + 2 * z8 + z9) - (z1 + 2 * z2 + z3)) / (8.0 * dy)

    dz_deast = dz_dcol
    dz_dnorth = -dz_drow  # rows run north -> south

    dz_deast[mask] = np.nan
    dz_dnorth[mask] = np.nan
    return dz_deast, dz_dnorth


def slope_aspect(arr: np.ndarray, transform):
    """Slope in degrees and downslope aspect in degrees clockwise from north."""
    dx, dy = _cell_metres(transform, arr.shape)
    ge, gn = _horn_gradients(arr, dx, dy)
    slope = np.degrees(np.arctan(np.hypot(ge, gn)))
    # Downslope direction is the negative gradient; azimuth is atan2(east, north).
    aspect = np.degrees(np.arctan2(-ge, -gn)) % 360.0
    aspect[np.hypot(ge, gn) < 1e-12] = np.nan  # flat cells have no aspect
    return slope, aspect


def tri(arr: np.ndarray) -> np.ndarray:
    """Terrain Ruggedness Index (Riley 1999), metres.

    Root of the summed squared elevation differences between a cell and its
    eight neighbours. Units are metres, so it scales with cell size -- compare
    TRI only between grids of the same resolution.
    """
    p = np.pad(arr, 1, mode="edge")
    total = np.zeros_like(arr, dtype="float64")
    for dr in (0, 1, 2):
        for dc in (0, 1, 2):
            if dr == 1 and dc == 1:
                continue
            neigh = p[dr : dr + arr.shape[0], dc : dc + arr.shape[1]]
            total += (neigh - arr) ** 2
    out = np.sqrt(total)
    out[np.isnan(arr)] = np.nan
    return out


def vrm(arr: np.ndarray, transform) -> np.ndarray:
    """Vector Ruggedness Measure (Sappington 2007), dimensionless 0-1.

    Decomposes each cell's surface normal into a unit vector and measures how
    much the 3x3 neighbourhood's vectors disagree. Unlike TRI it separates
    ruggedness from steepness, which is why benthic habitat work prefers it.
    """
    slope, aspect = slope_aspect(arr, transform)
    s = np.radians(slope)
    a = np.radians(np.where(np.isnan(aspect), 0.0, aspect))
    xv = np.sin(s) * np.sin(a)
    yv = np.sin(s) * np.cos(a)
    zv = np.cos(s)

    def _sum3(m):
        p = np.pad(m, 1, mode="edge")
        acc = np.zeros_like(m, dtype="float64")
        for dr in (0, 1, 2):
            for dc in (0, 1, 2):
                acc += p[dr : dr + m.shape[0], dc : dc + m.shape[1]]
        return acc

    r = np.sqrt(_sum3(np.nan_to_num(xv)) ** 2
                + _sum3(np.nan_to_num(yv)) ** 2
                + _sum3(np.nan_to_num(zv)) ** 2)
    out = 1.0 - r / 9.0
    out[np.isnan(arr)] = np.nan
    return np.clip(out, 0.0, 1.0)


# --------------------------------------------------------------------------
# summary statistics
# --------------------------------------------------------------------------


def _stats(values: np.ndarray, weights: np.ndarray | None = None) -> dict | None:
    v = values[np.isfinite(values)]
    if v.size == 0:
        return None
    d = {
        "min": float(np.min(v)),
        "max": float(np.max(v)),
        "mean": float(np.mean(v)),
        "median": float(np.median(v)),
        "p10": float(np.percentile(v, 10)),
        "p90": float(np.percentile(v, 90)),
        "std": float(np.std(v)),
        "count": int(v.size),
    }
    if weights is not None:
        w = weights[np.isfinite(values)]
        if w.sum() > 0:
            d["area_weighted_mean"] = float(np.sum(v * w) / np.sum(w))
    return d


def area_summary(arr: np.ndarray, transform, meta: dict) -> dict:
    """Depth, area, volume and terrain statistics over the whole grid."""
    areas = np.broadcast_to(cell_areas(transform, arr.shape), arr.shape)
    valid = np.isfinite(arr)
    water = valid & (arr < 0)
    land = valid & (arr >= 0)

    depth = np.where(water, -arr, np.nan)  # positive metres below sea level
    slope, aspect = slope_aspect(arr, transform)
    ruggedness = tri(arr)
    vector_rugged = vrm(arr, transform)

    total_area = float(np.sum(areas[valid]))
    water_area = float(np.sum(areas[water]))
    volume = float(np.sum(depth[water] * areas[water])) if water.any() else 0.0

    out = {
        "grid": meta,
        "area_m2": total_area,
        "area_km2": total_area / 1e6,
        "water_area_km2": water_area / 1e6,
        "land_area_km2": float(np.sum(areas[land])) / 1e6,
        "water_fraction": (water_area / total_area) if total_area else None,
        "water_volume_m3": volume,
        "water_volume_km3": volume / 1e9,
        "depth_m": _stats(depth, areas),
        "elevation_m": _stats(np.where(valid, arr, np.nan), areas),
        "slope_deg": _stats(np.where(water, slope, np.nan), areas),
        "tri_m": _stats(np.where(water, ruggedness, np.nan), areas),
        "vrm": _stats(np.where(water, vector_rugged, np.nan), areas),
        "cell_size_m": {
            "x_min": float(np.min(_cell_metres(transform, arr.shape)[0])),
            "x_max": float(np.max(_cell_metres(transform, arr.shape)[0])),
            "y": float(_cell_metres(transform, arr.shape)[1]),
        },
    }
    if water.any():
        out["mean_depth_m"] = volume / water_area if water_area else None
        out["aspect_summary"] = _aspect_rose(aspect, water)
    out["hypsometry"] = hypsometry(arr, areas, valid)
    return out


def _aspect_rose(aspect: np.ndarray, mask: np.ndarray, bins: int = 8) -> dict:
    """Fraction of seabed facing each compass sector."""
    a = aspect[mask & np.isfinite(aspect)]
    if a.size == 0:
        return {}
    names = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    width = 360.0 / bins
    # Shift by half a bin so that due north lands in the middle of the N bin.
    idx = (((a + width / 2) % 360.0) / width).astype(int) % bins
    counts = np.bincount(idx, minlength=bins)
    return {names[i]: float(counts[i] / a.size) for i in range(bins)}


def hypsometry(arr: np.ndarray, areas: np.ndarray, valid: np.ndarray, steps: int = 60):
    """Cumulative area at or below each elevation -- the hypsometric curve."""
    v = arr[valid]
    if v.size == 0:
        return None
    w = areas[valid]
    lo, hi = float(np.min(v)), float(np.max(v))
    if hi - lo < 1e-6:
        return None
    levels = np.linspace(lo, hi, steps)
    order = np.argsort(v)
    vs, ws = v[order], w[order]
    cum = np.cumsum(ws)
    idx = np.searchsorted(vs, levels, side="right")
    cum_area = np.where(idx > 0, cum[np.clip(idx - 1, 0, len(cum) - 1)], 0.0)
    return {
        "elevation_m": [float(x) for x in levels],
        "cumulative_area_km2": [float(x / 1e6) for x in cum_area],
        "total_area_km2": float(cum[-1] / 1e6),
    }


# --------------------------------------------------------------------------
# contours
# --------------------------------------------------------------------------


def nice_levels(arr: np.ndarray, target: int = 10) -> list[float]:
    """Round contour intervals covering the grid's range."""
    v = arr[np.isfinite(arr)]
    if v.size == 0:
        return []
    lo, hi = float(np.min(v)), float(np.max(v))
    if hi - lo < 1e-6:
        return []
    raw = (hi - lo) / target
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000):
        if step >= raw:
            break
    start = np.ceil(lo / step) * step
    return [float(x) for x in np.arange(start, hi, step)]


def contours(arr: np.ndarray, transform, levels: list[float] | None = None) -> dict:
    """Contour lines as a GeoJSON FeatureCollection in lon/lat."""
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib import pyplot as plt

    if levels is None:
        levels = nice_levels(arr)
    if not levels:
        return {"type": "FeatureCollection", "features": []}

    height, width = arr.shape
    lons = transform.c + (np.arange(width) + 0.5) * transform.a
    lats = transform.f + (np.arange(height) + 0.5) * transform.e
    lon2d, lat2d = np.meshgrid(lons, lats)

    fig = plt.figure()
    try:
        cs = plt.contour(lon2d, lat2d, np.ma.masked_invalid(arr), levels=levels)
        features = []
        # allsegs is one entry per level, each a list of (N,2) vertex arrays.
        for level, segs in zip(cs.levels, cs.allsegs):
            lines = [
                [[float(x), float(y)] for x, y in seg]
                for seg in segs
                if len(seg) >= 2
            ]
            if not lines:
                continue
            features.append({
                "type": "Feature",
                "properties": {
                    "elevation_m": float(level),
                    "depth_m": float(-level) if level < 0 else None,
                    "label": f"{abs(level):.0f} m"
                             + (" depth" if level < 0 else " elevation"),
                },
                "geometry": {"type": "MultiLineString", "coordinates": lines},
            })
    finally:
        plt.close(fig)
    return {"type": "FeatureCollection", "features": features}


# --------------------------------------------------------------------------
# grid preview image
# --------------------------------------------------------------------------


# FrostByte ramps. Both are built along the brand's own cyan and amber hues, so
# these maps sit beside the rest of the suite, but stepped for legibility as
# data rather than as UI accents.
#
# Elevation is diverging data with a meaningful zero, so it gets two hues that
# read as opposite (cool cyan below water, warm amber above) meeting at a
# desaturated slate exactly at sea level -- the midpoint has to read as
# "nothing" for the coastline to register. Deliberately NOT a rainbow map like
# matplotlib's "terrain": a multi-hue ramp invents boundaries the data does not
# have, and the eye cannot order its hues by magnitude.
_ELEV_STOPS = [
    (0.00, "#04222B"),  # deepest
    (0.14, "#00404F"),
    (0.28, "#005E73"),
    (0.40, "#007C97"),
    (0.47, "#0099B6"),
    (0.4955, "#5FCBE0"),  # shallow
    (0.50, "#7A8397"),   # sea level: neutral slate, reads as "nothing"
    (0.5045, "#E3C48F"),
    (0.60, "#BC8800"),
    (0.78, "#8A6200"),
    (1.00, "#4A3300"),  # highest land
]

# Slope has no meaningful midpoint, so it is sequential: one hue, and on a
# dark surface the near-zero end is the one that recedes toward the background.
_SLOPE_STOPS = ["#10222A", "#00505F", "#00768E", "#0099B6", "#00C0E4", "#41E4FF"]


# Ruggedness (TRI in metres, VRM 0-1) has no meaningful midpoint either, so it
# borrows the sequential ramp rather than inventing a third one.
_SEQUENTIAL = ("slope", "rugged", "vrm", "tri")


def colour_stops(kind: str = "depth") -> list[dict]:
    """The colour ramp, for the legend the UI draws beside the map."""
    if kind in _SEQUENTIAL:
        n = len(_SLOPE_STOPS)
        return [{"pos": i / (n - 1), "color": c} for i, c in enumerate(_SLOPE_STOPS)]
    return [{"pos": p, "color": c} for p, c in _ELEV_STOPS]


def colormap(kind: str = "depth"):
    """The same ramp as a matplotlib colormap.

    Every renderer goes through here — the browser's image overlay, the
    FrostByte product map, the guide's figures — so there is exactly one
    definition of what a depth looks like and no copy of it to fall out of date.
    """
    from matplotlib import colors

    if kind in _SEQUENTIAL:
        return colors.LinearSegmentedColormap.from_list("fb_bathy_seq", _SLOPE_STOPS)
    return colors.LinearSegmentedColormap.from_list("fb_bathy_div", _ELEV_STOPS)


def _half_ramp(name: str, lo: float, hi: float):
    """One side of the diverging ramp, rescaled to fill 0-1 on its own."""
    from matplotlib import colors

    stops = [(p, c) for p, c in _ELEV_STOPS if lo <= p <= hi]
    span = (stops[-1][0] - stops[0][0]) or 1.0
    rescaled = [((p - stops[0][0]) / span, c) for p, c in stops]
    return colors.LinearSegmentedColormap.from_list(name, rescaled)


def land_ramp_norm(values: np.ndarray, kind: str = "slope"):
    """(cmap, norm, label) for a derivative computed on LAND, not seabed.

    Slope and ruggedness on land and on seabed are the same quantity over
    ranges that differ by an order of magnitude — off Kharg the seabed spans
    about 0-2.5 degrees while the island itself reaches 47. Normalising the two
    together on one ramp puts the entire seabed in the bottom colour and turns
    a seabed product into a picture of the coastline. So land gets its own
    scale, and it gets it in the ELEVATION ramp's warm half, which is already
    what land means everywhere else in this suite. Two fields, two ranges, two
    colorbars, no invented common denominator.
    """
    from matplotlib import colors

    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise ValueError("nothing finite to color")
    vmax = max(float(np.percentile(finite, 98)), 1e-6)
    label = {"slope": "land slope (degrees)", "tri": "land TRI (m)",
             "rugged": "land VRM (0-1)", "vrm": "land VRM (0-1)"}.get(kind, f"land {kind}")
    return (_half_ramp("fb_terrain_land_seq", 0.5045, 1.0),
            colors.Normalize(vmin=0.0, vmax=vmax), label)


def ramp_norm(values: np.ndarray, kind: str = "depth"):
    """(cmap, norm, label) for an array, with the ends clipped sensibly.

    Where a box holds BOTH land and water, elevation is normalised about a HARD
    zero (TwoSlopeNorm centred on sea level) rather than about the data's own
    middle: the neutral slate in the ramp has to land exactly on the waterline
    or the coastline stops reading.

    Where a box is entirely water — an open-ocean or trench view, which is most
    of the ocean — that hard zero buys nothing and costs everything. The
    Mariana Trench spans 4000-8800 m, which is the bottom quarter of a ramp
    built to reach sea level, so the whole map came out one flat dark teal. So
    an all-water box gets the SUBMARINE half of the same ramp stretched over
    the depths actually present, and an all-land box the land half. Same
    colours, same order, no invented midpoint — the colorbar states the range
    either way, so nothing is hidden by the change.
    """
    from matplotlib import colors

    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise ValueError("nothing finite to color")
    if kind in _SEQUENTIAL:
        vmin = 0.0
        # 98th percentile, not the max: one ruggedness spike on a seamount flank
        # otherwise compresses the whole shelf into the bottom colour.
        vmax = max(float(np.percentile(finite, 98)), 1e-6)
        label = {"slope": "slope (degrees)", "tri": "TRI (m)",
                 "rugged": "VRM (0-1)", "vrm": "VRM (0-1)"}.get(kind, kind)
        return colormap(kind), colors.Normalize(vmin=vmin, vmax=vmax), label

    label = "elevation (m, negative is depth)"
    has_land = bool(np.any(finite >= 0))
    has_water = bool(np.any(finite < 0))
    # Clip the ends so one outlier cell cannot flatten the ramp for everything
    # else; percentiles, not min/max.
    p1 = float(np.percentile(finite, 1))
    p99 = float(np.percentile(finite, 99))

    if has_land and has_water:
        return (colormap("depth"),
                colors.TwoSlopeNorm(vmin=min(p1, -1.0), vcenter=0.0,
                                    vmax=max(p99, 1.0)),
                label)
    if has_water:                       # deepest -> shallow cyan, no slate
        vmin, vmax = p1, min(p99, -1e-6)
        cmap = _half_ramp("fb_bathy_sub", 0.0, 0.4955)
    else:
        vmin, vmax = max(p1, 0.0), p99
        cmap = _half_ramp("fb_bathy_land", 0.5045, 1.0)
    if vmax <= vmin:                    # a perfectly flat box still needs a range
        vmax = vmin + 1.0
    return cmap, colors.Normalize(vmin=vmin, vmax=vmax), label


def preview_png(arr: np.ndarray, kind: str = "depth") -> tuple[bytes, dict]:
    """Colour-mapped PNG of the grid for a Leaflet image overlay."""
    import io

    import matplotlib

    matplotlib.use("Agg")
    from PIL import Image

    if arr[np.isfinite(arr)].size == 0:
        raise ValueError("grid is entirely nodata")

    # Ramp, clipping and sea-level centring all live in ramp_norm, so this
    # overlay and the product map colour an identical grid identically.
    cmap, norm, label = ramp_norm(arr, kind)
    vmin, vmax = float(norm.vmin), float(norm.vmax)

    rgba = (cmap(norm(np.ma.masked_invalid(arr))) * 255).astype("uint8")
    rgba[~np.isfinite(arr), 3] = 0  # nodata is transparent, not a colour

    buf = io.BytesIO()
    Image.fromarray(rgba, mode="RGBA").save(buf, format="PNG")
    return buf.getvalue(), {
        "vmin": vmin,
        "vmax": vmax,
        "label": label,
        "stops": colour_stops(kind),
        "kind": kind,
    }
