#!/usr/bin/env python3
"""FrostByte — Sea-Surface Temperature Anomaly, and the two charts that make
one readable.

    python3 sst_anomaly.py anom     [out.png] --basin atl
    python3 sst_anomaly.py change   [out.png] --basin atl
    python3 sst_anomaly.py relative [out.png] --basin atl

WHY THREE CHARTS AND NOT ONE. An absolute SST map (atl_sst_currents.py and its
twins) answers "is the water warm enough" — 26 C, the number that has been on
every tropical chart since the 1950s. It cannot answer the two questions that
follow, and forecasters ask all three:

  anom      Departure from the 1991-2020 daily normal. Warm water in a place
            that is usually cool is a different setup from the same
            temperature where it belongs, because the ATMOSPHERE over it was
            built by the climatology, not by today's reading.

  change    How the departure moved over the last seven days. This is the
            chart that shows a cyclone's cold wake (a track drawn in blue,
            2-4 C of it after a slow major), the upwelling along a coast, and
            a warm pool actually building rather than merely being warm. A
            single anomaly map cannot tell "warming fast" from "warm and
            fading", and those forecast differently.

  relative  The departure minus the global-ocean mean departure — "relative
            SST". The tropical atmosphere adjusts toward the whole tropical
            ocean's temperature, so a basin at +0.5 C in a world at +0.5 C is
            not anomalously favorable: it is normal, with the thermodynamic
            ceiling raised everywhere. This is the measure that actually
            tracks basin activity (Vecchi & Soden 2007), and in a decade of
            record global SST it is the one that keeps an honest scale. On a
            plain anomaly map every basin has been orange for years.

The three ride the same data (fb_oisst: OISST v2.1 daily analysis minus the
1991-2020 daily normals, sliced per basin) and the same plate (fb_tropchart),
so they pair with the SST + currents chart, the genesis outlook and the shear
map at the same window and the same scale.

WHAT IS DRAWN ON TOP, on all three: the 26 C isotherm of today's ABSOLUTE
analysis, in black. An anomaly map with no absolute reference is a trap — +2 C
off Newfoundland is still water no cyclone can use, and +0.2 C at 29 C is fuel.
The isotherm puts the threshold back on the chart. The basin's reference box
(the Atlantic MDR; the genesis belt elsewhere) is outlined with its own
area-weighted mean quoted in the note line, so the chart carries a number you
can compare week to week instead of only a color you have to remember.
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
import os
import sys

import numpy as np

import fb_oisst
import fb_tropchart as plate_mod
from fb_tropchart import BasinPlate

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("sst_anomaly")

# What each mode draws: fill limits, contour step, colorbar tick step, and the
# words. The limits are chosen from what these fields actually DO, not from
# round numbers -- a +-5 C anomaly scale spends most of its colors on values
# the ocean never takes, and the resulting map is white everywhere that matters.
MODES = {
    "anom": {
        "stem": "sst_anomaly",
        "span": 4.0, "step": 0.2, "tick": 1.0,
        "title": "Sea Surface Temperature Anomaly",
        "bar": "SST Anomaly (°C) — departure from the {period} daily normal",
    },
    "change": {
        "stem": "ssta_7day_change",
        "span": 2.0, "step": 0.1, "tick": 0.5,
        "title": "SST Anomaly Change, Last 7 Days",
        "bar": "7-day change in SST anomaly (°C) — red warming, blue cooling",
    },
    "relative": {
        "stem": "ssta_vs_global",
        "span": 2.5, "step": 0.1, "tick": 0.5,
        "title": "Relative SST Anomaly (vs. Global Mean Anomaly)",
        "bar": "SST anomaly minus global-ocean mean anomaly (°C)",
    },
}

ISOTHERM_C = 26.0        # the tropical-cyclone threshold, drawn on every mode

# --- the fourth chart: MUR, the same ocean at 1 km -----------------------
# The three above are departures, and OISST's quarter degree is the right
# grain for a departure. It is the wrong grain for the OCEAN ITSELF: the Gulf
# Stream's north wall, a Loop Current eddy, a cold wake two days old and an
# upwelling front along a coast are all narrower than one OISST cell. JPL's
# MUR analysis (GHRSST L4, 0.01 degree, daily) resolves them, and NOAA's
# CoastWatch ERDDAP serves it openly and already subset -- so a basin plate
# asks for every Nth point (a whole basin at 1 km is fifty million cells and
# more pixels than the plate has), and says on the chart what N came to.
# Evan picked it over the OSTIA on the wishlist, which needs a Copernicus
# login, and over NOAA's two 5 km analyses.
MUR_ERDDAP = "https://coastwatch.pfeg.noaa.gov/erddap/griddap/jplMURSST41"
MUR_MAX_COLS = 1800
MODES["mur"] = {
    "stem": "sst_mur_1km",
    "title": "Sea Surface Temperature (MUR 1 km)",
    "bar": "Sea surface temperature (°C)",
}
# atl_sst_currents' own SST palette (the surface-temperature ramp, read in
# degrees C), copied rather than imported: that module builds it inside its
# render, and the two absolute-SST charts have to be the same colors.
_SST_STOPS = [
    (-100, "#F0F0F0"), (-80, "#000058"), (-60, "#0202BB"), (-40, "#15589B"),
    (-20, "#4180BB"), (-10, "#AD006B"), (-5, "#B6009E"), (0, "#FF01FF"),
    (5, "#7F1BB1"), (10, "#BA55D3"), (15, "#DA70D6"), (20, "#E0B0FF"),
    (25, "#AFEEEE"), (30, "#00FFFF"), (35, "#00FF00"), (40, "#32CD32"),
    (45, "#7CFC00"), (50, "#ADFF2F"), (55, "#FFFF00"), (60, "#FFD700"),
    (65, "#FFA500"), (70, "#FF8C00"), (75, "#FF4500"), (80, "#FF0000"),
    (85, "#DC143C"), (90, "#B22222"), (95, "#8B0000"), (100, "#A52A2A"),
    (105, "#8B4513"), (110, "#A0522D"), (115, "#CD853F"), (120, "#D2B48C"),
    (125, "#FFDDC1"), (130, "#FFFFFF")]


def mur_stride(extent, max_cols=MUR_MAX_COLS):
    """Every how-many 0.01 degree points a frame this wide can use."""
    return max(1, int(np.ceil((extent[1] - extent[0]) / 0.01 / max_cols)))


def mur_url(extent, stride):
    w, e, so, no = extent
    return (f"{MUR_ERDDAP}.nc?analysed_sst[(last)]"
            f"[({so:.2f}):{stride}:({no:.2f})][({w:.2f}):{stride}:({e:.2f})]")


def fetch_mur(extent):
    """(lon1d, lat1d, sst2d in C, day string, stride) for a frame, or None."""
    import tempfile
    import netCDF4
    import requests
    stride = mur_stride(extent)
    # MUR's grid ends at 179.99: a plate that runs to the dateline asks for
    # what is there
    ext = (max(extent[0], -179.99), min(extent[1], 179.99),
           max(extent[2], -89.99), min(extent[3], 89.99))
    try:
        r = requests.get(mur_url(ext, stride), timeout=300)
        r.raise_for_status()
    except Exception as e:                                     # noqa: BLE001
        log.error("MUR SST is not reachable on CoastWatch ERDDAP (%s).", e)
        return None
    tf = tempfile.NamedTemporaryFile(suffix=".nc", delete=False)
    tf.write(r.content); tf.close()
    try:
        ds = netCDF4.Dataset(tf.name)
        try:
            sst = np.ma.filled(ds.variables["analysed_sst"][0].astype("float64"),
                               np.nan)
            lat = np.asarray(ds.variables["latitude"][:], dtype="float64")
            lon = np.asarray(ds.variables["longitude"][:], dtype="float64")
            tv = ds.variables["time"]
            day = netCDF4.num2date(tv[0], tv.units)
        finally:
            ds.close()
    finally:
        os.unlink(tf.name)
    if np.nanmax(sst) > 100.0:                  # kelvin, if a server ever sends it
        sst = sst - 273.15
    return lon, lat, sst, f"{day.year:04d}-{day.month:02d}-{day.day:02d}", stride


def render_mur(output_path, basin="atl"):
    """Today's ocean at the grain its features have, on the basin plate."""
    import matplotlib.colors as mcolors
    spec = MODES["mur"]
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    got = fetch_mur(rec["extent"])
    if got is None:
        raise RuntimeError("MUR SST is not reachable, so there is no field "
                           "to draw.")
    lon, lat, sst, day, stride = got
    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    stops = [((v + 100.0) / 230.0, c) for v, c in _SST_STOPS]
    full = mcolors.LinearSegmentedColormap.from_list("ga_temp_cmap", stops)
    full_norm = mcolors.Normalize(vmin=-73.333, vmax=54.444)
    # The SAME colors at the same temperatures, but only the ocean's stretch
    # of the ramp (0-34 C): drawn on the whole -73..54 ramp the colorbar spent
    # three quarters of its length on temperatures no sea has.
    lo_c, hi_c = 0.0, 34.0
    cmap = mcolors.LinearSegmentedColormap.from_list(
        "ga_temp_ocean", full(full_norm(np.linspace(lo_c, hi_c, 256))))
    norm = mcolors.Normalize(vmin=lo_c, vmax=hi_c)
    # pcolormesh, not contourf: the point of this chart is the fronts, and a
    # contour fill rounds a 3 degree jump across ten kilometres into bands
    fill = ax.pcolormesh(lon, lat, np.ma.masked_invalid(sst), cmap=cmap,
                         norm=norm, shading="nearest", zorder=1,
                         rasterized=True)
    have_iso = False
    try:
        iso = ax.contour(lon, lat, plate_mod.smooth(np.nan_to_num(sst, nan=0.0),
                                                    sigma=2.0),
                         levels=[ISOTHERM_C], colors="black", linewidths=1.6,
                         zorder=3)
        for lb in ax.clabel(iso, inline=True, fontsize=10,  # weather_maps.CONTOUR_LABEL_FS
                            fmt=lambda v: f"{v:.0f}°C", colors="white"):
            lb.set_path_effects(plate.text_outline)
            lb.set_fontweight("bold")
        have_iso = True
    except Exception as e:                                     # noqa: BLE001
        log.warning("26 C isotherm not drawn (%s).", e)
    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])
    notes = []
    box_mean = plate_mod.ref_box_mean(sst, lon, lat, rec["ref_box"])
    if box_mean is not None:
        notes.append(f"{rec['ref_name']} mean {box_mean:.2f} °C.")
    notes.append(f"JPL MUR analysis, a 0.01° (1 km) grid, shown every "
                 f"{stride} km for a plate this wide: fronts, eddies, cold "
                 f"wakes and coastal upwelling that a quarter-degree analysis "
                 f"averages away.")
    if have_iso:
        notes.append("Black line: the 26 °C isotherm.")
    plate.colorbar(fill, 0.065, 0.55, spec["bar"],
                   ticks=np.arange(0, 35, 4), extend="both")
    plate.note(" ".join(notes), x_frac=0.065, w_frac=0.87)
    return plate.finish(f"{spec['title']} — {rec['pretty']}",
                        "JPL MUR v4.1 (GHRSST L4) via NOAA CoastWatch ERDDAP",
                        [f"MUR analysis {day}"], output_path)



def _field(mode, extent, slug):
    """(field, stamps, note_bits, sst, day) for one mode, or (None, ...).

    `stamps` are the header's valid-line pieces; `note_bits` the sentences the
    bottom note panel carries. Every mode needs today's analysis and its
    normal; `change` needs the week-ago pair as well, and `relative` one coarse
    global read.
    """
    anom, sst, day = fb_oisst.anomaly(extent, slug)
    if anom is None:
        return None, [], [], sst, day
    stamps = [f"OISST v2.1 analysis {day}"]
    notes = []

    if mode == "anom":
        notes.append(f"Departure from the OISST {fb_oisst.LTM_PERIOD} daily "
                     f"normal for this calendar day.")
        return anom, stamps, notes, sst, day

    if mode == "change":
        then = fb_oisst.week_before(day)
        prev, _prev_sst, prev_day = fb_oisst.anomaly(extent, slug, when=then)[0:3]
        if prev is None:
            log.error("The %s analysis is not available, so a 7-day change "
                      "cannot be computed.", then)
            return None, stamps, notes, sst, day
        prev = prev.assign_coords(lat=anom.lat.values, lon=anom.lon.values)
        stamps.append(f"vs. {prev_day}")
        notes.append("Change in the departure from normal, not in temperature "
                     "itself: the seasonal march is already removed, so blue "
                     "is water cooling faster than the calendar says it should "
                     "— a cold wake, or upwelling.")
        return (anom - prev), stamps, notes, sst, day

    gmean = fb_oisst.global_mean_anomaly(day)
    if gmean is None:
        log.error("The global mean anomaly could not be read, so a relative "
                  "anomaly cannot be computed.")
        return None, stamps, notes, sst, day
    stamps.append(f"global ocean {gmean:+.2f} °C")
    notes.append(f"Anomaly minus the area-weighted global-ocean "
                 f"(60°S–60°N) mean anomaly of {gmean:+.2f} °C. "
                 f"Zero here means 'as warm as the world is', not 'normal'.")
    return (anom - gmean), stamps, notes, sst, day


def render(mode, output_path, basin="atl"):
    """Draw one mode for one basin. Returns the path written."""
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; try: {', '.join(MODES)}")
    if mode == "mur":
        return render_mur(output_path, basin=basin)
    spec = MODES[mode]
    slug = plate_mod.basin_slug(basin)
    rec = plate_mod.BASINS[slug]
    extent = rec["extent"]

    field, stamps, notes, sst, day = _field(mode, extent, slug)
    if field is None:
        raise RuntimeError(
            "OISST is not reachable (or the week-ago analysis is missing), so "
            "there is no anomaly field to draw.")

    plate = BasinPlate(slug, note_room=True)
    ax = plate.ax
    span, step = spec["span"], spec["step"]
    levels = np.arange(-span, span + step / 2.0, step)
    cmap = plate_mod.diverging_cmap()
    fill = ax.contourf(field.lon, field.lat, field, levels=levels, cmap=cmap,
                       extend="both", zorder=1)
    # The zero line, thin and gray: on a diverging fill the eye finds the
    # white band, but "where exactly does this turn negative" is a question
    # about a line, and over a broad near-normal patch the white band is wide.
    try:
        ax.contour(field.lon, field.lat, field, levels=[0.0], colors="#5A5A5A",
                   linewidths=0.7, alpha=0.9, zorder=2.2)
    except Exception as e:                                     # noqa: BLE001
        log.debug("zero contour skipped (%s).", e)

    # The absolute threshold, back on the chart (see the module docstring).
    have_iso = False
    if sst is not None:
        try:
            iso = ax.contour(sst.lon, sst.lat, sst, levels=[ISOTHERM_C],
                             colors="black", linewidths=1.8, zorder=3)
            labels = ax.clabel(iso, inline=True, fontsize=10,
                               fmt=lambda v: f"{v:.0f}°C", colors="white")
            for lb in labels:
                lb.set_path_effects(plate.text_outline)
                lb.set_fontweight("bold")
            have_iso = True
        except Exception as e:                                 # noqa: BLE001
            log.warning("26 C isotherm not drawn (%s).", e)

    plate.features()
    plate.box(rec["ref_box"], label=rec["ref_name"])

    box_mean = plate_mod.ref_box_mean(field.values, field.lon.values,
                                      field.lat.values, rec["ref_box"])
    if box_mean is not None:
        notes.insert(0, f"{rec['ref_name']} mean {box_mean:+.2f} °C.")
    if have_iso:
        notes.append("Black line: today's 26 °C isotherm (absolute SST).")

    plate.colorbar(fill, 0.065, 0.55,
                   spec["bar"].format(period=fb_oisst.LTM_PERIOD),
                   ticks=np.arange(-span, span + 0.001, spec["tick"]),
                   extend="both")
    # One wide note under the colorbar rather than beside it: the sentences
    # are the reason the chart can be trusted, and squeezed into a third of
    # the width they wrapped into the colorbar panel.
    plate.note(" ".join(notes), x_frac=0.065, w_frac=0.87)

    return plate.finish(
        f"{spec['title']} — {rec['pretty']}",
        f"OISST v2.1 daily analysis  ·  {fb_oisst.LTM_PERIOD} normals",
        stamps, output_path)


def _main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte SST anomaly charts (anomaly, 7-day change, "
                    "relative to the global mean).")
    ap.add_argument("mode", choices=sorted(MODES), help="which chart to draw")
    ap.add_argument("out", nargs="?", default=None,
                    help="output PNG (a _YYYY_MM_DD_HHMMZ stamp is appended)")
    ap.add_argument("--basin", default="atl",
                    help="atl | epac | wpac (ATCF codes and the GUI's labels "
                         "are accepted too)")
    a = ap.parse_args(argv)
    slug = plate_mod.basin_slug(a.basin)
    out = a.out or f"{slug}_{MODES[a.mode]['stem']}.png"
    render(a.mode, out, a.basin)
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        sys.exit(_main())
    except Exception as e:                                     # noqa: BLE001
        log.error("The SST anomaly chart stopped: %s", e)
        raise
