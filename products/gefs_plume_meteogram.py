"""FrostByte — GEFS Ensemble Plume Meteogram.

A point forecast that shows the WHOLE GEFS ensemble as a plume: every member's
time-series for temperature, dewpoint, wind, precip, MSLP and CAPE, with the
inter-member spread envelope and the ensemble mean drawn over the spaghetti.
Where the deterministic forecast_meteogram.py answers "what's the forecast",
this answers "how confident is it" — the spread IS the product.

DATA — NOAA GEFS on the Open-Data S3 bucket (noaa-gefs-pds), the same 0.5°
pgrb2a ensemble the severe-14 suite pulls. This module REUSES gefs_severe's
byte-range plumbing verbatim (_url / _get / _parse_idx / _coalesce / MEMBERS /
resolve_cycle / _session) but decodes POINT-WISE via eccodes' nearest-gridpoint
lookup instead of the CONUS grid crop baked into gefs_severe._decode_blob — so a
plume works for ANY lat/lon on Earth, not just CONUS. 31 members (gec00 control
+ gep01..gep30), 6-hourly, out to f384 (16 days).

Location is an ICAO id or lat/lon (reusing forecast_meteogram's parser), and the
glass theme / header / legend styling are imported from forecast_meteogram so
this sits in the same visual family as the deterministic meteogram.

Climatology band: the temperature panel carries a shaded NCEP 1991-2020 daily
normal range (tmin..tmax) + normal-mean line, sampled at the point from the PSL
day.ltm files (surface_gauss/{tmin,tmax,air}.2m.day.ltm.nc), cached per ~1°
gridpoint. Coarse ~1.9° reanalysis, so its diurnal range runs a touch narrower
than NWS station normals — a reference band, not a station climatology. Fetch is
non-fatal: if PSL THREDDS is down the plume still renders without it.

USAGE:
  python3 gefs_plume_meteogram.py KATL [--hours 0-240/6] [out.png]
  python3 gefs_plume_meteogram.py 34.16/-84.79 --hours 0-384/6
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
import os
import sys
import logging
import argparse
import tempfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import timedelta

import numpy as np
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
import matplotlib.patheffects as pe

# GEFS byte-range primitives — reused verbatim (see module docstring).
import gefs_severe as gs
from gefs_severe import _url, _get, _parse_idx, _coalesce, MEMBERS, resolve_cycle

# Location parser + glass theme, shared with the deterministic meteogram.
from forecast_meteogram import (
    GLASS_ACCENT, GLASS_FILL, FIG_BG_COLOR, TEXT_OUTLINE,
    draw_frostbyte_header, style_legend,
)
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None
try:
    import airportsdata
except Exception:                                             # noqa: BLE001
    airportsdata = None

log = logging.getLogger("gefs_plume")

# Cache + output under the user-writable dirs (fb_paths) so they work in a
# read-only installed app; a dev checkout resolves them back in-tree.
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.output_dir()
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "gefs_plume")
except Exception:
    OUTPUT_DIR = os.path.join("output", "gefs_plume_meteogram")
    CACHE_DIR = os.path.join("cache", "gefs_plume")
KT = gs.KT

# idx (VAR, LEVEL) -> our field name. All confirmed present in pgrb2a.
_WANT = {
    ("TMP", "2 m above ground"): "t2m",
    ("RH", "2 m above ground"): "rh2m",
    ("UGRD", "10 m above ground"): "u10",
    ("VGRD", "10 m above ground"): "v10",
    ("APCP", "surface"): "apcp",
    ("PRMSL", "mean sea level"): "prmsl",
    ("CAPE", "180-0 mb above ground"): "cape",
    ("TCDC", "entire atmosphere"): "tcdc",
}


# ===========================================================================
# POINT FETCH  (byte-range primitives from gefs_severe + nearest-point decode)
# ===========================================================================
def _wanted_rows(rows, size_hint=None):
    """Match _WANT against idx rows -> [(offset, end, field)] in file order."""
    out = []
    for i, (_no, off, var, level) in enumerate(rows):
        field = _WANT.get((var, level))
        if not field:
            continue
        end = rows[i + 1][1] - 1 if i + 1 < len(rows) else size_hint
        out.append((off, end, field))
    return out


def _decode_point(blob, expect, lat, lon):
    """Decode a concatenated-GRIB blob and pull the value nearest (lat, lon) for
    each message, mapped POSITIONALLY to `expect` (None = decode-and-drop). Uses
    eccodes.codes_grib_find_nearest so no grid geometry is assumed — works for
    any point worldwide. lon is normalised to the grid's 0-360 frame."""
    import eccodes
    out = {}
    fields = list(expect)
    lon360 = lon % 360.0
    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as tf:
        tf.write(blob)
        path = tf.name
    try:
        with open(path, "rb") as f:
            while True:
                gid = eccodes.codes_grib_new_from_file(f)
                if gid is None:
                    break
                try:
                    if not fields:
                        raise RuntimeError("more GRIB messages than expected")
                    name = fields.pop(0)
                    if name is None:
                        continue
                    near = eccodes.codes_grib_find_nearest(gid, lat, lon360)[0]
                    v = near.value
                    miss = eccodes.codes_get(gid, "missingValue")
                    out[name] = np.nan if (v == miss or abs(v) > 1e15) else float(v)
                finally:
                    eccodes.codes_release(gid)
    finally:
        os.unlink(path)
    return out


def _fetch_member_step(cycle, mem, fhr, lat, lon):
    """All wanted fields at (lat, lon) for one member/step. Mirrors
    gefs_severe._fetch_member_step but point-wise. Returns {field: value}."""
    url = _url(cycle, mem, fhr)
    rows = _parse_idx(_get(url + ".idx", timeout=30).decode())
    spans = _wanted_rows(rows)
    have = {f for _s, _e, f in spans}
    # APCP/CAPE/TCDC are absent at f000; core thermodynamics must be present.
    core = {"t2m", "rh2m", "u10", "v10", "prmsl"}
    if not core.issubset(have):
        raise RuntimeError(f"{mem} f{fhr}: idx missing {core - have}")
    fields = {}
    for start, end, _names in _coalesce(spans):
        rng = f"bytes={start}-" if end is None else f"bytes={start}-{end}"
        blob = _get(url, headers={"Range": rng})
        expect = [_WANT.get((v, l)) for (_n, o, v, l) in rows
                  if o >= start and (end is None or o <= end)]
        fields.update(_decode_point(blob, expect, lat, lon))
    return fields


# Derived series names -> panel data. Raw fields kept too.
_FIELDS = ("t2m", "rh2m", "u10", "v10", "apcp", "prmsl", "cape", "tcdc")


def fetch_plume(lat, lon, hours="0-240/6", members=None, cycle=None,
                progress=True, max_workers=20):
    """Build the member × step arrays at (lat, lon). Returns a dict with
    `fhrs`, `valid` (datetimes), `members` (kept), and one (nmem, nstep) float
    array per field. Missing member-steps are NaN. Cached per (cycle, point,
    horizon) under cache/gefs_plume/. `cycle` pins a cycle (else latest)."""
    cycle = cycle or resolve_cycle()
    members = members or MEMBERS
    fhrs = _parse_hours(hours)
    if len(fhrs) < 2:
        raise ValueError(
            f"--hours {hours!r} resolves to {fhrs or 'no'} forecast hour(s); a plume "
            "needs at least two. Use a horizon ('120') or a range ('0-240/6').")

    os.makedirs(CACHE_DIR, exist_ok=True)
    ckey = f"{cycle:%Y%m%d%H}_{lat:.3f}_{lon:.3f}_{fhrs[0]}-{fhrs[-1]}_{len(members)}"
    cpath = os.path.join(CACHE_DIR, ckey + ".npz")
    if os.path.exists(cpath):
        z = np.load(cpath, allow_pickle=True)
        out = {k: z[k] for k in z.files}
        out["cycle"] = cycle
        out["valid"] = [cycle + timedelta(hours=int(h)) for h in out["fhrs"]]
        log.info("plume: loaded cached %s", os.path.basename(cpath))
        return out

    nmem, nstep = len(members), len(fhrs)
    arr = {f: np.full((nmem, nstep), np.nan, dtype=np.float32) for f in _FIELDS}
    tasks = [(mi, si, mem, fhr)
             for mi, mem in enumerate(members)
             for si, fhr in enumerate(fhrs)]
    done = 0
    total = len(tasks)
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futs = {ex.submit(_fetch_member_step, cycle, mem, fhr, lat, lon): (mi, si)
                for (mi, si, mem, fhr) in tasks}
        for fut in as_completed(futs):
            mi, si = futs[fut]
            try:
                vals = fut.result()
                for f in _FIELDS:
                    if f in vals and vals[f] is not None:
                        arr[f][mi, si] = vals[f]
            except Exception as e:                            # noqa: BLE001
                log.debug("member-step %s/%s failed: %s", mi, si, e)
            done += 1
            if progress and done % max(1, total // 40) == 0:
                pct = done / total
                # PROGRESS protocol the GUI job bar understands.
                print(f"PROGRESS {pct:.3f} GEFS plume {done}/{total} member-steps",
                      flush=True)

    out = {"fhrs": np.array(fhrs), "members": np.array(members), **arr}
    # Drop members that came back all-NaN (never posted / dropped).
    keep = [i for i in range(nmem) if np.isfinite(arr["t2m"][i]).any()]
    if len(keep) < nmem:
        for f in _FIELDS:
            out[f] = arr[f][keep]
        out["members"] = out["members"][keep]
    np.savez_compressed(cpath, **{k: v for k, v in out.items()
                                  if k not in ("cycle", "valid")})
    out["cycle"] = cycle
    out["valid"] = [cycle + timedelta(hours=int(h)) for h in fhrs]
    log.info("plume: fetched %d members × %d steps at %.3f/%.3f",
             len(out["members"]), nstep, lat, lon)
    return out


def _parse_hours(spec, cap=384):
    """'0-240/6' | '0,24,48' | '120' -> sorted fhr list. f000 kept (thermo only).

    A lone number is a HORIZON, not a single step: '120' == '0-120/6'. A plume is
    a time series, and one isolated forecast hour draws no line at all — every
    panel comes back blank with a singleton x-axis that matplotlib expands into
    a multi-year span."""
    spec = str(spec).strip()
    if spec.lstrip('+').isdigit():
        spec = f"0-{int(spec)}/6"
    out = set()
    for part in spec.split(','):
        part = part.strip()
        if not part:
            continue
        if '-' in part:
            rng, _, step = part.partition('/')
            a, _, b = rng.partition('-')
            step = int(step) if step else 6
            out.update(range(int(a), int(b) + 1, max(step, 1)))
        else:
            out.add(int(part))
    return sorted(h for h in out if 0 <= h <= cap)


# ===========================================================================
# DERIVED SERIES
# ===========================================================================
def _dewpoint_f(t2m_k, rh):
    """2-m dewpoint (°F) from temperature (K) + RH (%), Magnus."""
    tc = t2m_k - 273.15
    rh = np.clip(rh, 1.0, 100.0)
    g = np.log(rh / 100.0) + 17.625 * tc / (243.04 + tc)
    tdc = 243.04 * g / (17.625 - g)
    return tdc * 9.0 / 5.0 + 32.0


# ---------------------------------------------------------------------------
# Climatological normal band (NCEP 1991-2020 daily long-term means)
# ---------------------------------------------------------------------------
_LTM_BASE = ("https://psl.noaa.gov/thredds/dodsC/Datasets/"
             "ncep.reanalysis.derived/surface_gauss/")
_LTM_FILES = {'tmax': 'tmax.2m.day.ltm.nc', 'tmin': 'tmin.2m.day.ltm.nc',
              'air': 'air.2m.day.ltm.nc'}


def _ltm_point_series(lat, lon):
    """Full 365-day NCEP daily-normal 2 m tmax/tmin/mean (°F) at the nearest
    gaussian grid point to (lat, lon). Cached per ~1° gridpoint (the climatology
    is a coarse ~1.9° reanalysis, so rounding costs nothing) since it's date-
    independent — one fetch serves any cycle. Returns {'tmax','tmin','air'} of
    length-365 °F arrays, or None if PSL THREDDS is unreachable."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    key = f"ltm_{round(lat):+03d}_{round(lon) % 360:03d}.npz"
    cpath = os.path.join(CACHE_DIR, key)
    if os.path.exists(cpath):
        try:
            z = np.load(cpath)
            return {k: z[k] for k in _LTM_FILES}
        except Exception:                                    # noqa: BLE001
            pass
    try:
        import xarray as xr
        lon360 = lon % 360
        out = {}
        for k, f in _LTM_FILES.items():
            ds = xr.open_dataset(_LTM_BASE + f, decode_times=False)
            pt = ds[k].sel(lat=lat, lon=lon360, method='nearest').load().values
            ds.close()
            out[k] = (np.asarray(pt, dtype='float64') - 273.15) * 9.0 / 5.0 + 32.0
        np.savez_compressed(cpath, **out)
        return out
    except Exception as e:                                    # noqa: BLE001
        logging.info("Climo band unavailable (%s): %s", type(e).__name__, e)
        return None


def _climo_band(lat, lon, times):
    """Normal daily range aligned to the plume's `times`: (lo_F, hi_F, mean_F)
    from the NCEP daily tmin/tmax/mean climatology, or None on failure. Each
    forecast step maps to its day-of-year, so the band steps daily."""
    ser = _ltm_point_series(lat, lon)
    if ser is None:
        return None
    doy = np.array([min(t.timetuple().tm_yday, 365) - 1 for t in times])
    return ser['tmin'][doy], ser['tmax'][doy], ser['air'][doy]


def _panels(P):
    """Assemble the plottable (member, step) series in display units."""
    t_f = (P["t2m"] - 273.15) * 9.0 / 5.0 + 32.0
    td_f = _dewpoint_f(P["t2m"], P["rh2m"])
    wspd = np.hypot(P["u10"], P["v10"]) * 2.23694          # m/s -> mph
    apcp_in = np.nan_to_num(P["apcp"], nan=0.0) / 25.4       # mm -> in (6-h bucket)
    cum_in = np.cumsum(apcp_in, axis=1)                      # cumulative precip
    mslp = P["prmsl"] / 100.0                               # Pa -> hPa
    cape = P["cape"]
    return {
        "Temperature (°F)": t_f,
        "Dewpoint (°F)": td_f,
        "Wind (mph)": wspd,
        "Cumulative precip (in)": cum_in,
        "MSLP (hPa)": mslp,
        "CAPE (J/kg)": cape,
    }


# ===========================================================================
# FIGURE
# ===========================================================================
def plume_stats(data):
    """Per-step (p10, p25, p50, p75, p90, mean) over the members present.

    Split out of _plume_panel so the interactive export reads the SAME numbers
    the figure drew rather than recomputing its own. A percentile is cheap; two
    implementations of one that quietly disagree are not."""
    finite = np.isfinite(data)
    n = data.shape[1]
    p10, p25, p50, p75, p90, mean = (np.full(n, np.nan) for _ in range(6))
    for s in range(n):
        col = data[finite[:, s], s]
        if col.size:
            p10[s], p25[s], p50[s], p75[s], p90[s] = \
                np.percentile(col, [10, 25, 50, 75, 90])
            mean[s] = col.mean()
    return p10, p25, p50, p75, p90, mean


def _plume_panel(ax, times, data, control_idx, color, fill_lo_hi=True,
                 show_median=False):
    """Draw one plume: member spaghetti + 10-90% envelope + mean + control.
    `show_median` adds a dotted per-step median — used on cumulative precip,
    where the mean alone overstates rain when only a wet minority of members
    fires (the mean of an accumulation can only ever climb)."""
    p10, p25, p50, p75, p90, mean = plume_stats(data)
    if fill_lo_hi:
        ax.fill_between(times, p10, p90, color=color, alpha=0.14, zorder=1,
                        linewidth=0)
    ax.fill_between(times, p25, p75, color=color, alpha=0.22, zorder=1.5,
                    linewidth=0)
    # Member spaghetti (thin, translucent).
    for m in range(data.shape[0]):
        if m == control_idx:
            continue
        ax.plot(times, data[m], color=color, alpha=0.16, linewidth=0.6, zorder=2)
    # Control member (dashed white) + ensemble mean (bold).
    if control_idx is not None and control_idx < data.shape[0]:
        ax.plot(times, data[control_idx], color='white', alpha=0.7, linewidth=1.1,
                linestyle=(0, (5, 2)), zorder=3, label='Control')
    ax.plot(times, mean, color=color, linewidth=2.8, zorder=4,
            path_effects=TEXT_OUTLINE, label='Ensemble mean')
    if show_median:
        ax.plot(times, p50, color=color, linewidth=2.0, zorder=4.2,
                linestyle=(0, (1, 1.4)), path_effects=TEXT_OUTLINE,
                label='Ensemble median')
    return mean


# ---------------------------------------------------------------------------
# Interactive export — hands the finished plume to fb_meteogram_web, which
# drops a browser-side copy next to the PNG. Everything here is what the
# figure already drew; nothing is recomputed, so the two cannot disagree
# about what the ensemble says.
# ---------------------------------------------------------------------------
def _emit_interactive(P, series, order, colors, climo, lat, lon, loc_label,
                      png_path):
    import fb_meteogram_web as W

    members = list(P["members"])
    control_idx = members.index("gec00") if "gec00" in members else None
    # Display units and decimals per panel, matching how the figure labels
    # them — CAPE to the joule reads wrong, precip to the tenth of an inch
    # hides the difference between a trace and a quarter inch.
    style = {
        "Temperature (°F)":        ("°F",    1, None),
        "Dewpoint (°F)":           ("°F",    1, None),
        "Wind (mph)":              ("mph",   1, 0.0),
        "Cumulative precip (in)":  ("in",    2, 0.0),
        "MSLP (hPa)":              ("hPa",   1, None),
        "CAPE (J/kg)":             ("J/kg",  0, 0.0),
    }

    panels = []
    for key in order:
        data = series[key]
        color = colors[key]
        unit, digits, floor = style.get(key, (None, 1, None))
        p10, p25, p50, p75, p90, mean = plume_stats(data)

        bands = []
        # Precip gets no 10-90 fill on the figure (fill_lo_hi=False there),
        # so it gets none here either.
        if key != "Cumulative precip (in)":
            bands.append(W.band("p1090", "10–90% spread", p10, p90, color, 0.14))
        bands.append(W.band("p2575", "25–75% spread", p25, p75, color, 0.22))
        if key == "Temperature (°F)" and climo is not None:
            lo, hi, _mn = climo
            bands.insert(0, W.band("climo", "Normal range (1991–2020)",
                                   lo, hi, "#9aa7b8", 0.16))

        lines = [W.series("mean", "Ensemble mean", mean, color, 2.8, emphasis=True)]
        if key == "Cumulative precip (in)":
            lines.append(W.series("median", "Ensemble median", p50, color, 2.0,
                                  dash=[1, 2]))
        if key == "Temperature (°F)" and climo is not None:
            lines.append(W.series("normal", "Normal mean", climo[2], "#c8d2df",
                                  1.2, dash=[1, 2]))
        if control_idx is not None:
            lines.append(W.series("ctrl", "Control (gec00)", data[control_idx],
                                  "#ffffff", 1.1, dash=[5, 2]))

        panels.append(W.panel(
            key.split(" (")[0].lower().replace(" ", "_"), key,
            unit=unit, color=color, digits=digits, floor=floor,
            series_=lines,
            members_=W.members(members, data, color),
            bands=bands))

    hemi_ns, hemi_ew = ('N' if lat >= 0 else 'S'), ('E' if lon >= 0 else 'W')
    where = loc_label or f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
    out_dir = os.path.dirname(png_path) or OUTPUT_DIR
    base = os.path.splitext(os.path.basename(png_path))[0]
    return W.emit(
        out_dir, base,
        meta={"title": f"GEFS Ensemble Plume — {where}",
              "subtitle": (f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
                           f" · {len(members)} members · 0.5° pgrb2a"),
              "location": where,
              "lat": float(lat), "lon": float(lon),
              "stamp": f"{P['cycle']:%Y-%m-%d %HZ} cycle",
              "slug": base},
        times=P["valid"], panels=panels,
        png_name=os.path.basename(png_path))


def generate_plume(P, lat, lon, loc_label=None, output=None):
    from matplotlib.patches import FancyBboxPatch  # noqa: F401 (theme parity)
    series = _panels(P)
    times = P["valid"]
    members = list(P["members"])
    control_idx = members.index("gec00") if "gec00" in members else None

    # Climatological normal band for the temperature panel (non-fatal).
    climo = _climo_band(lat, lon, times)

    order = ["Temperature (°F)", "Dewpoint (°F)", "Wind (mph)",
             "Cumulative precip (in)", "MSLP (hPa)", "CAPE (J/kg)"]
    colors = {
        "Temperature (°F)": "#ff7043", "Dewpoint (°F)": "#4fcf6a",
        "Wind (mph)": "#00BFFF", "Cumulative precip (in)": "#5b8def",
        "MSLP (hPa)": "#c58cff", "CAPE (J/kg)": "#f4c430",
    }

    fig = plt.figure(figsize=(18, 20), facecolor=FIG_BG_COLOR)
    gs_ = fig.add_gridspec(len(order), 1, hspace=0.14, left=0.07, right=0.965,
                           top=0.925, bottom=0.05)
    axes = []
    for i, key in enumerate(order):
        ax = fig.add_subplot(gs_[i], sharex=axes[0] if axes else None)
        axes.append(ax)
        ax.set_facecolor('#20262F')
        for sp in ax.spines.values():
            sp.set_color(GLASS_ACCENT)
        ax.tick_params(colors='white', labelsize=9)
        ax.grid(True, color='#3A4450', linewidth=0.6, alpha=0.7)
        # Normal daily-range band behind the temperature plume (1991-2020).
        if key == "Temperature (°F)" and climo is not None:
            lo, hi, mn = climo
            ax.fill_between(times, lo, hi, color='#9aa7b8', alpha=0.16, zorder=0.3,
                            linewidth=0, label='Normal range (1991–2020)')
            ax.plot(times, mn, color='#c8d2df', alpha=0.7, linewidth=1.2,
                    linestyle=(0, (1, 1.5)), zorder=0.5, label='Normal mean')
        _plume_panel(ax, times, series[key], control_idx, colors[key],
                     fill_lo_hi=(key != "Cumulative precip (in)"),
                     show_median=(key == "Cumulative precip (in)"))
        ax.set_ylabel(key, color='#00BFFF', fontsize=11, fontweight='bold',
                      path_effects=[pe.withStroke(linewidth=2.5, foreground='black'), pe.Normal()])
        if i == 0:
            leg = ax.legend(loc='upper left', fontsize=9, ncol=3)
            style_legend(leg)
        if key == "CAPE (J/kg)":
            ax.set_ylim(bottom=0)
        if key == "Cumulative precip (in)":
            ax.set_ylim(bottom=0)

    axes[-1].xaxis.set_major_formatter(mdates.DateFormatter('%a\n%m/%d %HZ'))
    axes[-1].xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=12))
    for lb in axes[-1].get_xticklabels():
        lb.set_color('white')

    # Header (glass plate + emblem), echoing the deterministic meteogram.
    hemi_ns, hemi_ew = ('N' if lat >= 0 else 'S'), ('E' if lon >= 0 else 'W')
    where = loc_label or f"{abs(lat):.2f}°{hemi_ns}, {abs(lon):.2f}°{hemi_ew}"
    nmem = len(members)
    title = (f"GEFS Ensemble Plume — {where}   ·   "
             f"{P['cycle']:%Y-%m-%d %HZ} cycle   ·   {nmem} members")
    draw_frostbyte_header(fig, title, x0=0.07, x1=0.965, band_bottom=0.955)
    fig.text(0.07, 0.938, "Shaded = 10–90% & 25–75% inter-member spread   ·   "
             "bold = ensemble mean   ·   dotted = precip median   ·   "
             "dashed white = control",
             fontsize=10, color=GLASS_ACCENT, fontweight='bold',
             path_effects=TEXT_OUTLINE, ha='left', va='center')

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    if output is None:
        tag = (loc_label or f"{lat:.2f}_{lon:.2f}").replace('/', '_').replace(' ', '')
        output = os.path.join(OUTPUT_DIR, f"gefs_plume_{tag}.png")
    base, ext = os.path.splitext(output)
    final = f"{base}_{P['cycle']:%Y%m%d%H}Z{ext or '.png'}"
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=axes)
    plt.savefig(final, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {final}")

    # Interactive copy, next to the PNG. Non-fatal by design: a failure here
    # costs the browser-side plume and nothing else — the figure is already
    # on disk and reported.
    try:
        _emit_interactive(P, series, order, colors, climo, lat, lon,
                          loc_label, final)
    except Exception as e:                                    # noqa: BLE001
        log.warning("interactive plume export skipped (%s): %s",
                    type(e).__name__, e)

    return final


# ===========================================================================
# LOCATION PARSING (ICAO or lat/lon) + CLI
# ===========================================================================
def parse_location(loc_input):
    """'lat/lon' or ICAO -> (lat, lon, label). Mirrors forecast_meteogram.main."""
    loc_input = loc_input.strip()
    if '/' in loc_input:
        lat_str, lon_str = loc_input.split('/')
        return round(float(lat_str), 4), round(float(lon_str), 4), None
    icao = loc_input.upper()
    if len(icao) == 3:
        icao = 'K' + icao
    if airportsdata is None:
        raise RuntimeError("airportsdata not installed; use lat/lon instead.")
    airports = airportsdata.load('ICAO')
    if icao not in airports:
        raise RuntimeError(f"Unknown ICAO code: {icao}")
    a = airports[icao]
    return round(a['lat'], 4), round(a['lon'], 4), icao


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte GEFS ensemble plume meteogram.")
    p.add_argument('location', help="ICAO (KATL) or lat/lon (34.16/-84.79)")
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--hours', default='0-240/6', help="forecast-hour spec (default 0-240/6)")
    p.add_argument('--run', default=None, help="pin cycle YYYYMMDDHH")
    args = p.parse_args(argv)

    lat, lon, label = parse_location(args.location)
    cycle = resolve_cycle(args.run)
    log.info("GEFS plume at %.3f/%.3f (%s), cycle %s", lat, lon, label or '-', cycle)
    P = fetch_plume(lat, lon, hours=args.hours, cycle=cycle)
    generate_plume(P, lat, lon, loc_label=label, output=args.output)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
