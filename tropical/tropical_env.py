#!/usr/bin/env python3
"""FrostByte — the basin environment charts that are not the shear map.

    python3 tropical_env.py dryair   [out.png] --basin atl
    python3 tropical_env.py dust     [out.png] --basin atl
    python3 tropical_env.py steering [out.png] --basin atl

WHY THESE THREE. A basin's genesis outlook says where something might form and
the shear map says what would tear it apart. Between them sits everything else
a forecaster actually checks before believing a genesis area, and until now
none of it was in the suite:

  dryair    Mid-level (700-500 hPa) mean relative humidity, with total
            precipitable water contoured over it. Dry air is the other half of
            the environment: a wave under 10 kt of shear that entrains 35%
            air at 600 hPa still dies, and the shear map cannot say so. The
            layer mean is used rather than a single level because entrainment
            happens through a depth, and a 700 hPa map alone misses a dry
            slot that sits at 550.

  dust      Saharan Air Layer: dust optical depth at 550 nm from GEFS-
            Aerosols, with the 700 hPa dry-air line from GFS over it. The SAL
            is three things at once -- dust, dry air, and a mid-level easterly
            jet -- and the dust is the part you can see from space and the
            part that is genuinely predicted by a model. Drawn for any basin;
            it is the Atlantic's signature problem in July-August, and the
            Arabian Sea's in its own season.

  steering  The 850-200 hPa mass-weighted mean flow, with 500 hPa heights over
            it: where a system in this basin would be TAKEN. The deep-layer
            mean is the standard steering estimate for a mature cyclone; the
            height field beside it shows the ridge doing the steering, which
            is the thing that actually changes in a forecast.

DATA. GFS 0.25 deg analyses and GEFS-Aerosols, both through the NOMADS
grib-filter and both through fb_gfsbox, so a throttled NOMADS is told apart
from a missing cycle and every subset is cached per cycle. The dust chart
reads two sources at once and stamps both cycles, because they are not the
same age: the aerosol run trails the atmospheric one by hours.

All three draw on the shared basin plate (fb_tropchart), at the same windows
as the genesis outlook, the shear map and the SST charts.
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
import logging
import sys

import numpy as np

import fb_gfsbox as gfs
import fb_tropchart as plate_mod
from fb_tropchart import BasinPlate, smooth

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tropical_env")

MS_TO_KT = 1.94384

# The pressure levels the deep-layer mean is taken over, and the layer edges
# that weight them. The weights are layer thicknesses in hPa (they sum to
# 850-200 = 650), which is what "mass-weighted" means for a field sampled on
# standard levels: the 700-500 slab carries more of the cyclone's mass than
# the 250-225 one and must not count the same.
DLM_LEVELS = (850, 700, 500, 400, 300, 250, 200)
DLM_EDGES = (850, 775, 600, 450, 350, 275, 225, 200)


def dlm_weights(levels=DLM_LEVELS, edges=DLM_EDGES):
    """Mass weights for a pressure-level mean, normalized to 1."""
    w = np.array([edges[i] - edges[i + 1] for i in range(len(levels))],
                 dtype="float64")
    return w / w.sum()


def _moist_cmap():
    """Dry brown through a pale middle to a deep moist teal. Deliberately not
    a rainbow: the question this fill answers is "is there dry air here", and
    the eye should find brown without reading a key."""
    import matplotlib.colors as mcolors
    stops = [(0.00, "#3E2412"), (0.15, "#7B4B1E"), (0.30, "#B07B3A"),
             (0.45, "#D9BE8C"), (0.55, "#E8E6DA"), (0.68, "#9FCFA8"),
             (0.82, "#3FA07C"), (0.92, "#1C7A83"), (1.00, "#10455C")]
    return mcolors.LinearSegmentedColormap.from_list("fb_moisture", stops)


def _dust_cmap():
    """Clean air to thick dust: a pale haze that deepens through Saharan tan
    into brick. The bottom stop is nearly the sea color on purpose, so a clean
    ocean does not get painted."""
    import matplotlib.colors as mcolors
    stops = [(0.00, "#EDE7D9"), (0.18, "#E4CF9B"), (0.38, "#D9A94F"),
             (0.58, "#C2762A"), (0.78, "#9A4A1E"), (1.00, "#5E2412")]
    return mcolors.LinearSegmentedColormap.from_list("fb_dust", stops)


def _speed_cmap():
    """Calm to fast for the steering flow: the suite's cyan through green and
    gold to red, so a 30 kt deep-layer flow reads as fast at a glance."""
    import matplotlib.colors as mcolors
    stops = [(0.00, "#1B3A4B"), (0.18, "#1F7A8C"), (0.38, "#35B37E"),
             (0.55, "#9FD356"), (0.72, "#F2C14E"), (0.88, "#F2743D"),
             (1.00, "#C4342B")]
    return mcolors.LinearSegmentedColormap.from_list("fb_speed", stops)


def _cycle_stamp(cycle, what="GFS"):
    return f"{what} {cycle:%Y-%m-%d %HZ} analysis"


# =====================================================================
# DRY AIR
# =====================================================================
def render_dryair(output_path, basin="atl"):
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    fields = [gfs.isobaric("rh700", "RH", "r", 700),
              gfs.isobaric("rh600", "RH", "r", 600),
              gfs.isobaric("rh500", "RH", "r", 500),
              gfs.column("pwat", "PWAT", "pwat")]
    box = gfs.fetch(rec["extent"], fields, f"dry_{slug}")
    if box is None:
        raise RuntimeError("GFS is not reachable, so there is no moisture "
                           "field to draw.")
    lon, lat = box["lon"], box["lat"]
    # The layer mean, not a level: 700, 600 and 500 weighted by the slabs they
    # represent between 750 and 450 hPa.
    rh = (box["rh700"] * 0.45 + box["rh600"] * 0.33 + box["rh500"] * 0.22)

    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    fill = ax.contourf(lon, lat, rh, levels=np.arange(0, 101, 5),
                       cmap=_moist_cmap(), extend="neither", zorder=1)
    # The dry threshold as a line, because "below 40%" is the number people
    # actually quote at a briefing.
    dry = ax.contour(lon, lat, smooth(rh), levels=[40.0], colors="#5E2412",
                     linewidths=1.6, zorder=2.4)
    labels = ax.clabel(dry, inline=True, fontsize=9, fmt="%d%%", colors="white")
    pw = ax.contour(lon, lat, smooth(box["pwat"]), levels=[30, 45, 60],
                    colors="#0B2545", linewidths=0.9, linestyles="dashed",
                    alpha=0.85, zorder=2.6)
    labels += ax.clabel(pw, inline=True, fontsize=8, fmt="%d mm", colors="white")
    for lb in labels:
        lb.set_path_effects(plate.text_outline)
        lb.set_fontweight("bold")

    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])
    mean_rh = plate_mod.ref_box_mean(rh, lon, lat, rec["ref_box"])
    mean_pw = plate_mod.ref_box_mean(box["pwat"], lon, lat, rec["ref_box"])

    plate.colorbar(fill, 0.065, 0.55,
                   "700–500 hPa mean relative humidity (%)",
                   ticks=np.arange(0, 101, 10))
    bits = []
    if mean_rh is not None:
        bits.append(f"{rec['ref_name']} mean {mean_rh:.0f}% mid-level RH"
                    + (f", {mean_pw:.0f} mm precipitable water." if mean_pw
                       is not None else "."))
    bits.append("Brown is air a developing system would entrain and die on; "
                "the 40% line is the usual briefing threshold. Dashed navy: "
                "total precipitable water.")
    plate.note(" ".join(bits))
    return plate.finish(
        f"Mid-Level Dry Air — {rec['pretty']}",
        "GFS 0.25° analysis  ·  700–500 hPa mean RH with total "
        "precipitable water",
        [_cycle_stamp(box["cycle"])], output_path)


# =====================================================================
# SAHARAN AIR LAYER / DUST
# =====================================================================
def render_dust(output_path, basin="atl"):
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    aer = gfs.fetch(rec["extent"], [gfs.aerosol("dust"),
                                    gfs.aerosol("total", gfs.AEROSOL_TOTAL)],
                    f"dust_{slug}", source=gfs.GEFS_CHEM)
    if aer is None:
        raise RuntimeError("GEFS-Aerosols is not reachable, so there is no "
                           "dust field to draw.")
    # The dry air that travels with the dust. Optional: a chart with the
    # plume and no RH line is still the chart; one with no plume is not.
    met = gfs.fetch(rec["extent"], [gfs.isobaric("rh700", "RH", "r", 700)],
                    f"dustrh_{slug}")

    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    levels = [0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.65, 0.8, 1.0, 1.25, 1.5]
    fill = ax.contourf(aer["lon"], aer["lat"], aer["dust"], levels=levels,
                       cmap=_dust_cmap(), extend="max", zorder=1.5,
                       alpha=0.92)
    labels = []
    if met is not None:
        dry = ax.contour(met["lon"], met["lat"], smooth(met["rh700"]),
                         levels=[40.0],
                         colors="#8B1A1A", linewidths=1.5,
                         linestyles="dashed", zorder=2.5)
        labels += ax.clabel(dry, inline=True, fontsize=9, fmt="40%% RH",
                            colors="white")
    for lb in labels:
        lb.set_path_effects(plate.text_outline)
        lb.set_fontweight("bold")

    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])
    mean_d = plate_mod.ref_box_mean(aer["dust"], aer["lon"], aer["lat"],
                                    rec["ref_box"])
    peak = float(np.nanmax(aer["dust"])) if np.isfinite(aer["dust"]).any() else None

    plate.colorbar(fill, 0.065, 0.55,
                   "Dust aerosol optical depth, 550 nm — GEFS-Aerosols",
                   ticks=[0.05, 0.1, 0.2, 0.3, 0.5, 0.8, 1.0, 1.5])
    bits = []
    if mean_d is not None:
        bits.append(f"{rec['ref_name']} mean dust AOD {mean_d:.2f}"
                    + (f", basin peak {peak:.2f}." if peak else "."))
    bits.append("AOD above about 0.3 is a visible haze layer and a suppressed "
                "environment; the dashed red line is 700 hPa RH at 40%, the "
                "dry air the dust rides with.")
    plate.note(" ".join(bits))
    stamps = [_cycle_stamp(aer["cycle"], "GEFS-Aerosols")]
    if met is not None:
        stamps.append(_cycle_stamp(met["cycle"]))
    return plate.finish(
        f"Saharan Air Layer — Dust & Dry Air — {rec['pretty']}",
        "GEFS-Aerosols dust optical depth  ·  GFS 700 hPa relative humidity",
        stamps, output_path)


# =====================================================================
# DEEP-LAYER STEERING
# =====================================================================
def render_steering(output_path, basin="atl"):
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    fields = []
    for mb in DLM_LEVELS:
        fields.append(gfs.isobaric(f"u{mb}", "UGRD", "u", mb))
        fields.append(gfs.isobaric(f"v{mb}", "VGRD", "v", mb))
    fields.append(gfs.isobaric("z500", "HGT", "gh", 500))
    box = gfs.fetch(rec["extent"], fields, f"steer_{slug}")
    if box is None:
        raise RuntimeError("GFS is not reachable, so there is no steering "
                           "flow to draw.")
    lon, lat = box["lon"], box["lat"]
    w = dlm_weights()
    u = sum(wi * box[f"u{mb}"] for wi, mb in zip(w, DLM_LEVELS))
    v = sum(wi * box[f"v{mb}"] for wi, mb in zip(w, DLM_LEVELS))
    speed_kt = np.hypot(u, v) * MS_TO_KT

    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    import cartopy.crs as ccrs
    from matplotlib import patheffects
    levels = np.arange(0, 46, 2.5)
    fill = ax.contourf(lon, lat, speed_kt, levels=levels, cmap=_speed_cmap(),
                       extend="max", zorder=1)
    lon2, lat2 = np.meshgrid(lon, lat)
    # Above the land fill, not under it: streamplot's arrow patches ignore
    # the call's zorder, so a flow drawn "under" the coastline came out with
    # its lines hidden over land and its arrowheads still showing.
    strm = ax.streamplot(lon2, lat2, u, v, color="white", linewidth=0.9,
                         density=2.0, arrowsize=1.1,
                         transform=ccrs.PlateCarree(), zorder=6.0)
    strm.lines.set_path_effects([patheffects.Stroke(linewidth=2.2,
                                                    foreground="black"),
                                 patheffects.Normal()])
    # The ridge doing the steering. 588 dam is the line every tropical
    # forecaster reads the subtropical ridge off, so it is drawn heavier.
    z = smooth(box["z500"] / 10.0)                           # m -> dam
    hgt = ax.contour(lon, lat, z, levels=np.arange(504, 600, 6),
                     colors="#0B2545", linewidths=0.9, alpha=0.9, zorder=6.4)
    ridge = ax.contour(lon, lat, z, levels=[588], colors="#FFD700",
                       linewidths=2.2, zorder=6.5)
    labels = ax.clabel(hgt, inline=True, fontsize=8, fmt="%d", colors="white")
    labels += ax.clabel(ridge, inline=True, fontsize=9, fmt="%d dam",
                        colors="white")
    for lb in labels:
        lb.set_path_effects(plate.text_outline)
        lb.set_fontweight("bold")

    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])

    mu = plate_mod.ref_box_mean(u, lon, lat, rec["ref_box"])
    mv = plate_mod.ref_box_mean(v, lon, lat, rec["ref_box"])
    plate.colorbar(fill, 0.065, 0.55,
                   "850–200 hPa mass-weighted mean wind (kt)",
                   ticks=np.arange(0, 46, 5))
    bits = []
    if mu is not None and mv is not None:
        toward = (np.degrees(np.arctan2(mu, mv)) + 360.0) % 360.0
        bits.append(f"{rec['ref_name']} mean steering "
                    f"{np.hypot(mu, mv) * MS_TO_KT:.0f} kt toward "
                    f"{toward:.0f}°.")
    bits.append("Streamlines are where a mature system would be carried, not "
                "where the surface wind blows; gold is the 588 dam contour, "
                "the subtropical ridge axis a recurve has to get around.")
    plate.note(" ".join(bits))
    return plate.finish(
        f"Deep-Layer Steering Flow — {rec['pretty']}",
        "GFS 0.25° analysis  ·  850–200 hPa mean wind with 500 hPa heights",
        [_cycle_stamp(box["cycle"])], output_path)


PRODUCTS = {
    "dryair": (render_dryair, "dry_air"),
    "dust": (render_dust, "saharan_dust"),
    "steering": (render_steering, "steering_flow"),
}


def _main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte tropical basin environment charts.")
    ap.add_argument("product", choices=sorted(PRODUCTS))
    ap.add_argument("out", nargs="?", default=None,
                    help="output PNG (a _YYYY_MM_DD_HHMMZ stamp is appended)")
    ap.add_argument("--basin", default="atl", help="atl | epac | wpac")
    a = ap.parse_args(argv)
    slug = plate_mod.basin_slug(a.basin)
    fn, stem = PRODUCTS[a.product]
    fn(a.out or f"{slug}_{stem}.png", a.basin)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        sys.exit(_main())
    except Exception as e:                                     # noqa: BLE001
        log.error("The environment chart stopped: %s", e)
        raise
