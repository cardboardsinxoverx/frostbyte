#!/usr/bin/env python3
"""FrostByte — Tropical Cyclone Heat Potential and the depth of the 26 C water.

    python3 ocean_heat.py [out.png] --basin atl

WHY, in one line: sea-surface temperature is the lid on the fuel tank, and this
is how much is in it.

A hurricane mixes the upper ocean it sits on. A 30 C skin over 20 m of warm
water above a cold thermocline cools itself out in half a day -- the cold wake
on the SST-anomaly-change chart is exactly that happening -- while the same 30
C over a 120 m warm layer feeds the storm indefinitely, which is why rapid
intensification over the Loop Current, the Gulf Stream's warm eddies and the
W. Pacific warm pool is a different animal from the same SST over a shallow
shelf. Tropical cyclone heat potential (TCHP, also "ocean heat content" in TC
usage) integrates that:

    TCHP = rho * cp * integral from the surface to D26 of (T(z) - 26) dz

with rho = 1026 kg/m3, cp = 3993 J/(kg K), reported in kJ/cm2, and D26 the
depth of the 26 C isotherm. The operational numbers people quote from it:
below about 50 kJ/cm2 a cyclone is running on what it can mix up and will
struggle; above about 100 kJ/cm2 the ocean stops being the limit and rapid
intensification is on the table if the atmosphere allows it. Both lines are
drawn.

THE DATA, and why it is this one. The field needs a 3-D ocean analysis, which
in 2026 is a short list of one that is free, global, current and subsettable:
the Navy's ESPC-D-V02 (the operational successor to HYCOM GOFS 3.1) on
tds.hycom.org, through its OPeNDAP best-estimate aggregation. What it replaced
is worth recording so nobody re-walks the search: NOMADS retired OPeNDAP
entirely in 2025, so RTOFS is whole-file only and its 3-D daily temperature
file is 816 MB a day; the older GLBy0.08/expt_93.0 aggregation is still served
but stopped updating in September 2024; AOML's TCHP page is behind auth; and
CoastWatch's ERDDAP answers 502 as often as not.

Read at a stride (1/3 degree by default): the basin windows are 100 degrees
wide, the full 1/12 degree field is tens of megabytes through OPeNDAP, and
nothing on a basin-scale heat-potential map is decided at an eighth of a
degree. The computed TCHP and D26 fields are cached per basin per analysis
day, because the analysis updates daily and the read is the slow part.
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
import argparse
import hashlib
import json
import logging
import os
import sys
import time

import numpy as np

import fb_tropchart as plate_mod
from fb_tropchart import BasinPlate, smooth
# The 0-360 longitude cut, borrowed from the OISST module: it is a function of
# the grid's convention, not of the dataset, and ESPC's axis is the same 0-360
# one OISST uses.
from fb_oisst import cut as cut_window

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("ocean_heat")

ESPC_URL = ("https://tds.hycom.org/thredds/dodsC/FMRC_ESPC-D-V02_t3z/"
            "FMRC_ESPC-D-V02_t3z_best.ncd")
RHO = 1026.0             # kg/m3, upper-ocean seawater
CP = 3993.0              # J/(kg K)
T_REF = 26.0             # the isotherm TCHP is measured above
MAX_DEPTH = 300.0        # deeper than any D26 the tropics produce
STRIDE = 4               # 1/12 deg -> 1/3 deg
CACHE_TTL_S = 12 * 3600

# The two operational thresholds, drawn as lines on every chart.
TCHP_SUPPORT = 50.0      # below this a cyclone is mixing up its own limit
TCHP_RI = 100.0          # above this the ocean is not what stops it


def _cache_paths(slug, day, extent=None, stride=None):
    """Where one basin's computed TCHP/D26 lives.

    The window and the stride are IN the key, not just the basin name: the
    globe reads the same module for a different box at a different stride
    under its own slug, and a key that ignored them would hand one caller the
    other's grid -- a field of the right numbers over the wrong ocean, which
    is the failure mode nobody notices.
    """
    import fb_paths
    d = os.path.join(fb_paths.CACHE_DIR, "ocean_heat")
    os.makedirs(d, exist_ok=True)
    tag = ""
    if extent is not None or stride is not None:
        key = f"{[round(float(v), 3) for v in (extent or ())]}|{stride}"
        tag = "_" + hashlib.sha1(key.encode()).hexdigest()[:8]
    base = os.path.join(d, f"tchp_{slug}{tag}_{day}")
    return base + ".npz", base + ".json"


def _cache_read(slug, day, extent=None, stride=None):
    try:
        npz, side = _cache_paths(slug, day, extent, stride)
        if not (os.path.exists(npz) and os.path.exists(side)):
            return None
        if time.time() - os.path.getmtime(npz) > CACHE_TTL_S:
            return None
        d = np.load(npz)
        out = {k: d[k].copy() for k in d.files}
        d.close()
        with open(side, encoding="utf-8") as fh:
            out.update(json.load(fh))
        log.info("ocean heat: cache hit (%s %s).", slug, day)
        return out
    except Exception as e:                                     # noqa: BLE001
        log.debug("ocean heat cache unreadable (%s).", e)
        return None


def _cache_store(slug, day, res, extent=None, stride=None):
    try:
        npz, side = _cache_paths(slug, day, extent, stride)
        np.savez_compressed(npz + ".tmp.npz", lon=res["lon"], lat=res["lat"],
                            tchp=res["tchp"], d26=res["d26"], sst=res["sst"])
        os.replace(npz + ".tmp.npz", npz)
        with open(side, "w", encoding="utf-8") as fh:
            json.dump({"analysis": res["analysis"]}, fh)
    except Exception as e:                                     # noqa: BLE001
        log.debug("ocean heat not cached (%s).", e)


def tchp_from_profile(temp, depth, t_ref=T_REF):
    """(TCHP in kJ/cm2, D26 in m) from a temperature profile stack.

    `temp` is (nz, ny, nx) in C on ascending `depth` (m). The integral runs
    from the surface down to the FIRST crossing of `t_ref` — not over every
    warm layer in the column, which would add an inversion below the
    thermocline that no cyclone can ever reach. A column whose surface is
    already at or below the reference gets zero, not a negative number.
    """
    temp = np.asarray(temp, dtype="float64")
    depth = np.asarray(depth, dtype="float64")
    excess = temp - t_ref
    nz = depth.size
    integral = np.zeros(temp.shape[1:], dtype="float64")
    d26 = np.zeros(temp.shape[1:], dtype="float64")
    # Land and under-resolved columns: NaN in, NaN out.
    valid = np.isfinite(excess[0])
    active = valid & (excess[0] > 0)
    for k in range(nz - 1):
        a0, a1 = excess[k], excess[k + 1]
        dz = depth[k + 1] - depth[k]
        both = active & np.isfinite(a0) & np.isfinite(a1) & (a1 > 0)
        integral = np.where(both, integral + 0.5 * (a0 + a1) * dz, integral)
        d26 = np.where(both, depth[k + 1], d26)
        # The layer the isotherm sits in: take the warm fraction of it, then
        # this column is finished.
        cross = active & np.isfinite(a0) & (a0 > 0) & ~(np.isfinite(a1) & (a1 > 0))
        frac = np.where(cross & np.isfinite(a1) & (a0 != a1),
                        a0 / np.maximum(a0 - a1, 1e-6), 0.0)
        integral = np.where(cross, integral + 0.5 * a0 * frac * dz, integral)
        d26 = np.where(cross, depth[k] + frac * dz, d26)
        active = active & ~cross
    # J/m2 -> kJ/cm2 is a factor of 1e-7 (1e-3 kJ per J, 1e-4 m2 per cm2).
    tchp = RHO * CP * integral * 1e-7
    return (np.where(valid, tchp, np.nan),
            np.where(valid, d26, np.nan))


def _window_strided(da, extent, stride):
    """The basin window off a 1/12-degree global array, by INDEX slices.

    Everything here is basic slicing on purpose. A `.sel(lon=slice(a, b))` is
    fine, but anything fancy — a sortby, a boolean mask, an index array —
    makes xarray materialize the whole global field through OPeNDAP first,
    which for this dataset is 4251 x 4500 x 25 levels and a chart that never
    arrives. The stride is applied in the same slice, so only the points that
    will be drawn ever cross the network.
    """
    import xarray as xr
    from fb_oisst import window as _fetch_window
    lo, hi, la0, la1 = _fetch_window(extent, pad=2.0)
    lat = np.asarray(da.lat.values)
    lon = np.asarray(da.lon.values)
    j0, j1 = int(np.searchsorted(lat, la0)), int(np.searchsorted(lat, la1)) + 1
    da = da.isel(lat=slice(j0, j1, stride))

    def _run(a, b):
        i0, i1 = int(np.searchsorted(lon, a)), int(np.searchsorted(lon, b)) + 1
        return da.isel(lon=slice(i0, i1, stride))

    if lo >= 0.0:                                   # east of Greenwich
        return _run(lo, hi)
    if hi <= 0.0:                                   # west of it
        out = _run(lo + 360.0, hi + 360.0)
        return out.assign_coords(lon=out.lon - 360.0)
    west = _run(lo + 360.0, 360.0)
    west = west.assign_coords(lon=west.lon - 360.0)
    east = _run(0.0, hi)
    return xr.concat([west, east], dim="lon") if east.lon.size else west


def fetch(extent, slug, stride=STRIDE, url=ESPC_URL):
    """{'lon','lat','tchp','d26','sst','analysis'} over the basin window."""
    import xarray as xr
    from datetime import datetime, timezone

    ds = xr.open_dataset(url, drop_variables=["tau"])
    try:
        times = ds.time.values
        now = np.datetime64(datetime.now(timezone.utc).replace(tzinfo=None), "s")
        past = times[times <= now]
        # The best-estimate aggregation runs days into the FUTURE; a heat
        # potential chart stamped "analysis" must not quietly be a forecast.
        pick = past[-1] if past.size else times[0]
        day = str(pick)[:10]
        hit = _cache_read(slug, str(pick)[:13], extent, stride)
        if hit is not None:
            return hit
        sub = ds["water_temp"].sel(time=pick, depth=slice(0.0, MAX_DEPTH))
        sub = _window_strided(sub, extent, stride)
        log.info("ocean heat: reading ESPC %s (%s levels, %s), stride %d...",
                 day, sub.sizes.get("depth"), tuple(sub.shape[1:]), stride)
        t0 = time.time()
        sub = sub.load()
        log.info("ocean heat: read in %.0fs.", time.time() - t0)
    finally:
        ds.close()

    temp = np.asarray(sub.values, dtype="float64")
    tchp, d26 = tchp_from_profile(temp, np.asarray(sub.depth.values))
    res = {"lon": np.asarray(sub.lon.values, dtype="float64"),
           "lat": np.asarray(sub.lat.values, dtype="float64"),
           "tchp": tchp.astype("float32"), "d26": d26.astype("float32"),
           "sst": temp[0].astype("float32"),
           "analysis": str(pick)[:19].replace("T", " ")}
    _cache_store(slug, str(pick)[:13], res, extent, stride)
    return res


def _tchp_cmap():
    """Cold-ocean navy through the useful greens into the red that means the
    ocean is not the limiting factor any more."""
    import matplotlib.colors as mcolors
    stops = [(0.00, "#10243A"), (0.12, "#1F5F8B"), (0.28, "#2E9E9E"),
             (0.45, "#4FB36B"), (0.60, "#C3D64A"), (0.74, "#F2B134"),
             (0.87, "#E8663D"), (1.00, "#8C1D18")]
    return mcolors.LinearSegmentedColormap.from_list("fb_tchp", stops)


def render(output_path, basin="atl", stride=STRIDE):
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    box = fetch(rec["extent"], slug, stride)

    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    lon, lat, tchp = box["lon"], box["lat"], box["tchp"]
    levels = np.arange(0, 161, 10)
    fill = ax.contourf(lon, lat, tchp, levels=levels, cmap=_tchp_cmap(),
                       extend="max", zorder=1)
    labels = []
    try:
        thr = ax.contour(lon, lat, smooth(tchp, 1.5),
                         levels=[TCHP_SUPPORT, TCHP_RI],
                         colors=["#FFFFFF", "#111111"], linewidths=[1.3, 1.8],
                         zorder=2.4)
        labels += ax.clabel(thr, inline=True, fontsize=10, fmt="%d",  # weather_maps.CONTOUR_LABEL_FS
                            colors="white")
        d26 = ax.contour(lon, lat, smooth(box["d26"], 1.5), levels=[50, 100],
                         colors="#0B2545", linewidths=0.9,
                         linestyles="dashed", alpha=0.9, zorder=2.6)
        labels += ax.clabel(d26, inline=True, fontsize=10, fmt="%d m",
                            colors="white")
    except Exception as e:                                     # noqa: BLE001
        log.warning("threshold contours not drawn (%s).", e)
    for lb in labels:
        lb.set_path_effects(plate.text_outline)
        lb.set_fontweight("bold")

    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])
    mean_q = plate_mod.ref_box_mean(tchp, lon, lat, rec["ref_box"])
    mean_d = plate_mod.ref_box_mean(box["d26"], lon, lat, rec["ref_box"])

    plate.colorbar(fill, 0.065, 0.55,
                   "Tropical cyclone heat potential (kJ cm⁻²)",
                   ticks=np.arange(0, 161, 20))
    bits = []
    if mean_q is not None:
        bits.append(f"{rec['ref_name']} mean {mean_q:.0f} kJ cm⁻²"
                    + (f", 26 °C water {mean_d:.0f} m deep." if mean_d
                       is not None else "."))
    bits.append(f"Heat above 26 °C in the whole warm layer, not the skin "
                f"temperature: under {TCHP_SUPPORT:.0f} a cyclone mixes up its "
                f"own limit (white line), over {TCHP_RI:.0f} the ocean is not "
                f"what stops it (black). Dashed navy: depth of the 26 °C "
                f"isotherm.")
    plate.note(" ".join(bits))
    return plate.finish(
        f"Ocean Heat Potential — {rec['pretty']}",
        "US Navy ESPC-D-V02 global ocean analysis  ·  TCHP with the 26 "
        "°C isotherm depth",
        [f"ESPC analysis {box['analysis']}Z"], output_path)


def _main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte tropical cyclone heat potential / D26 chart.")
    ap.add_argument("out", nargs="?", default=None)
    ap.add_argument("--basin", default="atl", help="atl | epac | wpac")
    ap.add_argument("--stride", type=int, default=STRIDE,
                    help="read every Nth ocean grid point (default 4 = 1/3 deg)")
    a = ap.parse_args(argv)
    slug = plate_mod.basin_slug(a.basin)
    render(a.out or f"{slug}_ocean_heat.png", a.basin, a.stride)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        sys.exit(_main())
    except Exception as e:                                     # noqa: BLE001
        log.error("The ocean heat chart stopped: %s", e)
        raise
