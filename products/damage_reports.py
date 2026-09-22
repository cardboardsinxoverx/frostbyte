#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Storm reports and damage surveys, as charts.

The still half of the damage-reports tab. fb_damage_globe puts the same data
on the spinning earth, where it can be queried; this puts it on a plate that
leaves the app — the thing you hand somebody, or put in a debrief.

FOUR PRODUCTS, AND EACH ANSWERS A DIFFERENT QUESTION

    reports   WHERE. The classic storm-report plate: a dot per report, colored
              by hazard, sized by magnitude, ringed where it is significant
              severe. The one everybody reaches for the morning after.

    density   WHERE IT WAS REALLY BAD. A dot map lies about a corridor: fifty
              reports along one squall line and fifty scattered over five
              states look the same at CONUS scale, because the eye counts
              clusters and not reports. This counts reports within 25 statute
              miles of every grid point -- SPC's own verification radius, the
              same one severe_verify.py scores the 14-day outlook against --
              so the number on the map means the same thing SPC's does.

    tracks    WHAT IT WAS RATED. The Damage Assessment Toolkit's surveyed
              tornado paths, colored by EF, with the survey points that earned
              the rating. Days behind the event and the only one of the four
              that is about damage rather than about weather.

    timeline  WHEN. Reports by hour through the convective day, stacked by
              hazard, with the states and offices that carried them. A dot map
              cannot say whether an outbreak was one violent hour or eighteen
              quiet ones, and that is usually the question being asked.

Every product honors FB_LITE (the minimal in-app header) through fb_banner the
way the rest of the map family does, and every one says which FEED drew it --
a count from the LSR archive and a count from SPC's filtered set are different
numbers for the same day, and a chart that does not say which it is is a chart
that will be quoted wrongly.

    python damage_reports.py reports out.png --region conus --hours 24
    python damage_reports.py reports out.png --source spc --day 20260519
    python damage_reports.py density out.png --region splains --day 20260519
    python damage_reports.py tracks  out.png --region se --days 30
    python damage_reports.py timeline out.png --day 20260519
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
from datetime import datetime, timedelta, timezone

import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.colors as mcolors
from matplotlib.lines import Line2D
import cartopy.crs as ccrs

import fb_banner
import fb_lsr
from gfswave_maps import (
    _ocean_figure, _draw_land, _finish, _glass_cbar,
    _TEXT_OUTLINE, GLASS_ACCENT, GLASS_FILL,
)

log = logging.getLogger("damage_reports")

try:
    import fb_paths
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
except Exception:                                          # noqa: BLE001
    OUTPUT_DIR = "output"


# ===========================================================================
# WHERE A CHART CAN BE FRAMED
#
# ONE set of sector names, taken from the tables that already own them rather
# than copied: the eleven SPC mesoscale sectors come out of weather_maps, so
# this tab's Southeast is the same box as the analysis tab's Southeast and
# will stay that way when one of them moves.
#
# The offshore boxes are this module's own, because the forecast engine's
# United States sectors are sized for a model grid and these are sized for
# where the reports are: Guam and American Samoa both file LSRs and neither
# is inside any existing table's view.
# ===========================================================================
def _regions():
    out = {"conus": ("CONUS", [-125.0, -66.5, 23.5, 50.0])}
    try:
        import weather_maps as wm
        for key, (label, extent) in wm.SPC_SECTORS.items():
            out[key] = (label, list(extent))
    except Exception as e:                                 # noqa: BLE001
        log.warning("SPC sectors unavailable (%s); CONUS only", e)
    out.update({
        "alaska":  ("Alaska", [-180.0, -129.0, 51.0, 72.0]),
        "hawaii":  ("Hawaii", [-161.0, -154.0, 18.0, 23.0]),
        "prcarib": ("Puerto Rico & the Virgin Islands",
                    [-68.2, -64.2, 17.2, 19.0]),
        "guam":    ("Guam & the Marianas", [143.5, 147.5, 12.5, 16.2]),
        "samoa":   ("American Samoa", [-171.6, -168.9, -14.9, -13.1]),
        # The whole country on one plate. It does NOT hold Guam or Samoa --
        # a view that reached both would be most of a hemisphere of empty
        # ocean -- so those keep their own boxes and this one says CONUS,
        # Alaska, Hawaii and the Caribbean.
        "us":      ("United States", [-172.0, -63.0, 14.0, 72.0]),
        # CANADA, for the Northern Tornadoes Project's surveys. The national
        # box is most of a hemisphere and nearly all of it has never had a
        # surveyed tornado in it, so the two boxes that hold the record --
        # the southern Ontario / St Lawrence corridor and the Prairies --
        # are offered beside it rather than making every Canadian chart a
        # continental one.
        "canada":  ("Canada", [-141.0, -52.0, 41.0, 70.0]),
        "onqc":    ("Ontario & Quebec", [-95.0, -64.0, 41.5, 52.0]),
        "prairies": ("Prairies", [-120.0, -89.0, 48.0, 57.0]),
        # ...and both countries at once, which is the only honest frame for
        # a corridor that crosses the border -- and they do: the same
        # squall line is an NWS storm report on one side of Lake Erie and an
        # NTP survey on the other.
        "namer":   ("North America", [-172.0, -52.0, 14.0, 72.0]),
    })
    return out


REGIONS = _regions()

# SPC verifies an outlook against reports within 25 statute miles of a point.
# The density product uses the same radius for the same reason severe_verify
# does: a number that means something different from SPC's number, drawn in
# SPC's idiom, is a number that will be read as SPC's.
RADIUS_KM = 40.2
KM_PER_DEG = 111.32

# The report-density ramp. Counts, not a continuous field -- so a listed
# colormap on integer bounds rather than a smooth one, and the lowest band
# starts at 1 because "no reports" is bare map, not the bottom color.
_DENSITY_BOUNDS = [1, 2, 3, 5, 8, 12, 20, 30, 50, 75, 100]
_DENSITY_COLORS = ["#1b3a5c", "#1e5378", "#1f7091", "#2a93a3", "#42b48d",
                   "#7ecd6a", "#c2dd4d", "#f2c53d", "#ef8f36", "#e0472f"]


def _norm_bounds(bounds, colors):
    cmap = mcolors.ListedColormap(colors)
    cmap.set_over(colors[-1])
    cmap.set_under((0, 0, 0, 0))
    return cmap, mcolors.BoundaryNorm(bounds, cmap.N)


# ===========================================================================
# THE WINDOW A CHART COVERS
# ===========================================================================
def resolve_window(args):
    """(start, end, words) for whatever the caller asked for.

    Three ways to ask, and they are not interchangeable:

      --day       one SPC convective day, 12Z to 12Z. The unit every severe
                  climatology is kept in, and the only unit the SPC feed
                  publishes at all.
      --hours     the last N hours from now. What "what is going on" means.
      --days      the last N calendar days. For the survey feed, which lags
                  the event by days and has nothing to say about today.
    """
    now = datetime.now(timezone.utc)
    if args.day:
        day = datetime.strptime(args.day, "%Y%m%d").replace(tzinfo=timezone.utc)
        start = day.replace(hour=12)
        end = start + timedelta(days=1)
        return start, end, f"convective day {start:%d %b %Y} (12Z–12Z)"
    if getattr(args, "days", None):
        end = now
        start = end - timedelta(days=int(args.days))
        return start, end, f"past {int(args.days)} days"
    hours = int(getattr(args, "hours", None) or 24)
    return now - timedelta(hours=hours), now, f"past {hours} h"


def _hazards(args):
    """The families to plot. `--hazards severe` is SPC's three; `all` is every
    family; otherwise a comma list of HAZARDS keys."""
    raw = (getattr(args, "hazards", None) or "severe").strip().lower()
    if raw == "all":
        return list(fb_lsr.HAZARDS)
    if raw == "severe":
        return list(fb_lsr.SEVERE)
    want = [k.strip() for k in raw.split(",") if k.strip()]
    bad = [k for k in want if k not in fb_lsr.HAZARDS]
    if bad:
        raise SystemExit(f"unknown hazard(s): {', '.join(bad)}  "
                         f"(have: {', '.join(fb_lsr.HAZARDS)})")
    return want


def _fetch(args, extent):
    """The reports a product draws, and the line that says where they are from.

    The extent is passed to the FETCH as well as used for the filter so the
    LSR feed's state parameter can narrow a long window server-side; the box
    filter still runs, because a state is not a rectangle.
    """
    start, end, words = resolve_window(args)
    kinds = _hazards(args)
    reps = fb_lsr.reports(args.source, start, end, kinds=kinds, extent=extent,
                          min_mag=getattr(args, "min_mag", None))
    return reps, start, end, words, fb_lsr.SOURCE_LABEL[args.source]


# ===========================================================================
# THE DOTS
# ===========================================================================
def _dot_size(rep):
    """Marker area for one report, in points^2.

    Below the family's severe criterion every report is the base size: a
    0.88 in stone and a 0.75 in stone differ by nothing worth an eye. Above
    it, area grows with magnitude and is CAPPED, because one 4-inch stone
    must not draw a circle that hides the county it fell in.
    """
    spec = fb_lsr.MAG_UNITS.get(rep["kind"])
    mag = rep.get("mag")
    if not spec or mag is None:
        return 34.0
    if mag <= spec["floor"]:
        return 34.0
    over = (mag - spec["floor"]) / max(spec["big"] - spec["floor"], 1e-6)
    return 34.0 + 120.0 * min(over, 2.0)


def _plot_reports(ax, reps, kinds):
    """Every report on the axes, quiet families first.

    Drawn in reverse rank order so tornadoes land ON TOP of the wind and hail
    that share their squall line. A tornado report under a hail dot is the one
    mistake this chart cannot make.
    """
    drawn = {}
    for kind in sorted(kinds, key=lambda k: -fb_lsr.HAZARDS[k]["rank"]):
        sub = [r for r in reps if r["kind"] == kind]
        if not sub:
            continue
        color = fb_lsr.HAZARDS[kind]["color"]
        ax.scatter([r["lon"] for r in sub], [r["lat"] for r in sub],
                   s=[_dot_size(r) for r in sub], c=color,
                   marker="o", linewidths=0.6, edgecolors="#0B0D12",
                   alpha=0.92, zorder=6 + fb_lsr.HAZARDS[kind]["rank"] * -0.1,
                   transform=ccrs.PlateCarree())
        # Significant severe gets a white ring rather than a bigger dot: at
        # CONUS scale a size ramp alone cannot separate a 2 in stone from a
        # 1.25 in one, and the 2 in stone is the story.
        sig = [r for r in sub if fb_lsr.significant(r)]
        if sig:
            ax.scatter([r["lon"] for r in sig], [r["lat"] for r in sig],
                       s=[_dot_size(r) * 2.6 for r in sig], facecolors="none",
                       edgecolors="#FFFFFF", linewidths=1.3, alpha=0.95,
                       zorder=8, transform=ccrs.PlateCarree())
        drawn[kind] = len(sub)
    return drawn


def _legend(ax, counts, sig=0):
    """The key, counted. A legend entry with no number beside it makes the
    reader go back to the map to find out whether that hazard happened."""
    handles = []
    for kind in sorted(counts, key=lambda k: fb_lsr.HAZARDS[k]["rank"]):
        h = fb_lsr.HAZARDS[kind]
        handles.append(Line2D([], [], marker="o", linestyle="none",
                              markersize=8, markerfacecolor=h["color"],
                              markeredgecolor="#0B0D12",
                              label=f"{h['label']}  ({counts[kind]})"))
    if sig:
        handles.append(Line2D([], [], marker="o", linestyle="none",
                              markersize=11, markerfacecolor="none",
                              markeredgecolor="#FFFFFF", markeredgewidth=1.3,
                              label=f"significant severe  ({sig})"))
    if not handles:
        return
    # LOWER RIGHT, not lower left: _finish anchors the FrostByte watermark in
    # the bottom-left corner of the map axes, and a key placed there covers
    # it on every chart in this family.
    leg = ax.legend(handles=handles, loc="lower right", framealpha=0.88,
                    facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT,
                    fontsize=9, labelcolor="white", borderpad=0.7)
    leg.set_zorder(20)


def _map_figure(extent, region_key):
    fig, ax, geom = _ocean_figure(extent)
    _draw_land(ax)
    try:
        import weather_maps as wm
        wm._draw_us_counties(ax, extent=extent)
    except Exception as e:                                 # noqa: BLE001
        log.debug("counties skipped: %s", e)
    return fig, ax, geom


def _valid_bits(start, end, reps, feed):
    """The chart's own provenance line: the window asked for, the window the
    data actually fills, and which feed. Taken from the reports rather than
    from the request, because a 24 h ask with three reports in one hour
    should say so."""
    first, last = fb_lsr.span(reps)
    bits = [f"window {start:%d/%H%MZ} – {end:%d/%H%MZ}"]
    if first and last:
        bits.append(f"reports {first:%d/%H%MZ} – {last:%d/%H%MZ}")
    bits.append(f"src: {feed}")
    return bits


# ===========================================================================
# PRODUCT 1 — the report map
# ===========================================================================
def render_reports(args, output):
    label, extent = REGIONS[args.region]
    reps, start, end, words, feed = _fetch(args, extent)
    print(f"PROGRESS 0.75 {len(reps)} reports", flush=True)

    fig, ax, geom = _map_figure(extent, args.region)
    counts = _plot_reports(ax, reps, _hazards(args))
    sig = sum(1 for r in reps if fb_lsr.significant(r))
    _legend(ax, counts, sig)
    ax.set_extent(extent, crs=ccrs.PlateCarree())

    if not reps:
        ax.text(0.5, 0.5, "no reports in this window",
                transform=ax.transAxes, ha="center", va="center",
                color="#9AA3B4", fontsize=16, fontweight="bold",
                path_effects=_TEXT_OUTLINE, zorder=20)

    title = f"Storm Reports — {label}"
    bits = [f"{len(reps)} reports", words] + _valid_bits(start, end, reps, feed)
    return _finish(fig, ax, geom, title, bits, output)


# ===========================================================================
# PRODUCT 2 — report density
# ===========================================================================
def report_density(reps, extent, radius_km=RADIUS_KM, dx=0.25):
    """(lons, lats, counts) — reports within `radius_km` of each grid point.

    The distance test carries a cos(lat) correction rather than being a degree
    box: at 45N a degree of longitude is 79 km, so an uncorrected box would
    reach nearly twice as far east-west as north-south and the map would show
    ellipses that are an artifact of the arithmetic. (severe_verify.grid_reports
    makes the same correction for the same reason, on its own fixed grid.)
    """
    w, e, s, n = extent
    if w > e:                     # a view across the antimeridian
        e += 360.0
    lons = np.arange(w, e + dx, dx)
    lats = np.arange(s, n + dx, dx)
    count = np.zeros((lats.size, lons.size), float)
    deg_lat = radius_km / KM_PER_DEG

    # WORKED ON A WINDOW, not on the whole grid. The obvious version tests
    # every cell in the view against every report, which at the resolution
    # this needs (see the note on dx in render_density) is hundreds of
    # millions of comparisons for one chart -- and all but a handful per
    # report are cells the circle could not possibly reach. Slicing to the
    # report's own neighborhood first is what makes a grid fine enough to
    # draw a ROUND circle affordable; on a coarse one the disks come out as
    # squares, which reads as a gridding artifact because it is one.
    for r in reps:
        rlat, rlon = r["lat"], r["lon"]
        if w > 180.0 and rlon < 0:
            rlon += 360.0
        coslat = max(np.cos(np.radians(rlat)), 1e-6)
        deg_lon = deg_lat / coslat
        j0 = int(np.searchsorted(lats, rlat - deg_lat, "left"))
        j1 = int(np.searchsorted(lats, rlat + deg_lat, "right"))
        i0 = int(np.searchsorted(lons, rlon - deg_lon, "left"))
        i1 = int(np.searchsorted(lons, rlon + deg_lon, "right"))
        if j0 >= j1 or i0 >= i1:
            continue
        LA, LO = np.meshgrid(lats[j0:j1], lons[i0:i1], indexing="ij")
        dy = (LA - rlat) * KM_PER_DEG
        # cos() taken at the REPORT's latitude, not at each cell's: the
        # circle is a circle around the report, and letting the scale vary
        # across the disk bends it into a wedge at high latitude.
        dxk = (LO - rlon) * KM_PER_DEG * coslat
        count[j0:j1, i0:i1] += ((dy * dy + dxk * dxk)
                                <= radius_km * radius_km)
    return lons, lats, count


def render_density(args, output):
    label, extent = REGIONS[args.region]
    reps, start, end, words, feed = _fetch(args, extent)
    print(f"PROGRESS 0.70 gridding {len(reps)} reports", flush=True)

    # THE GRID IS SIZED BY THE RADIUS, not by the view. A cell has to be
    # several times smaller than the 40 km disk or the disk is drawn as a
    # blocky cross -- 0.25 deg is 28 km, which puts about three cells across
    # a radius and looks like a gridding artifact. A twentieth of a degree is
    # about 5 km, which is round at any zoom; the view only sets how far past
    # that floor a hemispheric frame is allowed to coarsen, so a chart of the
    # whole country does not carry a million cells nobody can see.
    span = abs(extent[1] - extent[0]) or 1.0
    dx = max(0.05, round(span / 900.0, 3))
    lons, lats, count = report_density(reps, extent, dx=dx)

    fig, ax, geom = _map_figure(extent, args.region)
    cmap, norm = _norm_bounds(_DENSITY_BOUNDS, _DENSITY_COLORS)
    field = np.where(count >= 1, count, np.nan)
    mesh = ax.pcolormesh(lons, lats, field, cmap=cmap, norm=norm,
                         shading="nearest", alpha=0.85, zorder=5,
                         transform=ccrs.PlateCarree())
    # The reports themselves stay on top, small and dark: the fill says how
    # many, and the dots say exactly where, which is the pair a forecaster
    # reads together.
    if reps:
        ax.scatter([r["lon"] for r in reps], [r["lat"] for r in reps], s=5,
                   c="#0B0D12", alpha=0.65, linewidths=0, zorder=7,
                   transform=ccrs.PlateCarree())
    ax.set_extent(extent, crs=ccrs.PlateCarree())
    _glass_cbar(fig, geom, mesh, 0.14, 0.72,
                f"Reports within {RADIUS_KM * 0.621371:.0f} mi of a point",
                ticks=_DENSITY_BOUNDS,
                ticklabels=[f"{b:g}" for b in _DENSITY_BOUNDS], extend="max")

    peak = int(np.nanmax(count)) if count.size and np.nanmax(count) > 0 else 0
    title = f"Storm Report Density — {label}"
    bits = [f"{len(reps)} reports", f"peak {peak} within radius", words]
    bits += _valid_bits(start, end, reps, feed)
    return _finish(fig, ax, geom, title, bits, output)


# ===========================================================================
# PRODUCT 3 — surveyed damage tracks
# ===========================================================================
def render_tracks(args, output):
    label, extent = REGIONS[args.region]
    start, end, words = resolve_window(args)
    # BOTH SURVEY FEEDS, ALWAYS, and the box decides what is on the plate.
    #
    # The United States publishes surveyed paths through an ArcGIS service
    # run by the NWS and Canada through one run by a university, and the
    # obvious thing -- draw whichever feed --source names -- puts half a
    # storm on a North America frame. It is the SAME storm: a squall line
    # over Lake Erie is an NWS survey on one shore and an NTP survey on the
    # other, and a chart that shows one country's half of it is wrong in a
    # way the reader cannot see.
    #
    # So both are read and the view box filters them, which costs one extra
    # query on a frame that can only hold one country. That query is cached
    # (fb_lsr._ttl) and a settled survey window caches for a month, so the
    # cost is paid once; a plate that quietly drops half an outbreak cannot
    # be paid back at all.
    tracks, pts, feeds = [], [], []
    for feed in fb_lsr.SURVEY_SOURCES:
        got = fb_lsr.tracks(feed, start, end)
        near = fb_lsr.reports(feed, start, end, extent=extent)
        if got or near:
            feeds.append(fb_lsr.SOURCE_LABEL[feed])
        tracks += got
        pts += near
    # A track is kept when ANY of its vertices is in view: a path that starts
    # outside the box and ends inside it is still this chart's tornado.
    tracks = [t for t in tracks
              if any(fb_lsr.in_box(c[0], c[1], extent) for c in t["path"])
              # The FETCH is by calendar date, because that is the only way
              # the service can be asked; the WINDOW is 12Z-12Z or N days
              # back. Without this the points obeyed the window (they are
              # filtered in fb_lsr.reports) and the tracks did not, so the
              # two halves of one chart covered different spans.
              and (t["when"] is None or start <= t["when"] < end)]
    print(f"PROGRESS 0.75 {len(tracks)} tracks, {len(pts)} survey points",
          flush=True)

    fig, ax, geom = _map_figure(extent, args.region)
    # Survey points under the tracks, in the EF color of the point's own
    # rating -- they are the evidence, the track is the conclusion.
    if pts:
        ax.scatter([p["lon"] for p in pts], [p["lat"] for p in pts], s=9,
                   c=[fb_lsr.EF_COLORS.get(p["ef"], "#9AA3B4") for p in pts],
                   alpha=0.55, linewidths=0, zorder=5.5,
                   transform=ccrs.PlateCarree())
    seen, killed, hurt = {}, 0, 0
    for t in tracks:
        color = fb_lsr.EF_COLORS.get(t["ef"], fb_lsr.EF_COLORS["EFU"])
        lon = [c[0] for c in t["path"]]
        lat = [c[1] for c in t["path"]]
        # A casing under the line, the way the suite draws every track: an
        # EF0 green on a green field is invisible without one.
        ax.plot(lon, lat, color="#0B0D12", linewidth=4.4, solid_capstyle="round",
                zorder=7, transform=ccrs.PlateCarree())
        ax.plot(lon, lat, color=color, linewidth=2.6, solid_capstyle="round",
                zorder=7.1, transform=ccrs.PlateCarree())
        seen[t["ef"]] = seen.get(t["ef"], 0) + 1
        killed += int(t.get("deaths") or 0)
        hurt += int(t.get("injuries") or 0)
    ax.set_extent(extent, crs=ccrs.PlateCarree())

    # EF0 through EF5, then everything the survey could not rate. `sorted` on
    # the color dict does NOT do this -- an efscale the table has no entry for
    # ("TSTM/Wind" is one the DAT really uses) sorts as None and raises.
    def _ef_rank(ef):
        order = ["EF0", "EF1", "EF2", "EF3", "EF4", "EF5"]
        return (order.index(ef), "") if ef in order else (len(order), ef)

    handles = [Line2D([], [], color=fb_lsr.EF_COLORS.get(
                   ef, fb_lsr.EF_COLORS["EFU"]), linewidth=3,
                   label=f"{ef}  ({seen[ef]})")
               for ef in sorted(seen, key=_ef_rank)]
    if handles:
        leg = ax.legend(handles=handles, loc="lower right", framealpha=0.88,
                        facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT,
                        fontsize=9, labelcolor="white", borderpad=0.7)
        leg.set_zorder(20)
    else:
        ax.text(0.5, 0.5, "no surveyed tracks in this window\n"
                          "(surveys are filed days after the event)",
                transform=ax.transAxes, ha="center", va="center",
                color="#9AA3B4", fontsize=14, fontweight="bold",
                path_effects=_TEXT_OUTLINE, zorder=20)

    miles = sum(t.get("length_mi") or 0.0 for t in tracks)
    title = f"Surveyed Damage Tracks — {label}"
    bits = [f"{len(tracks)} tracks", f"{miles:.0f} path miles",
            f"{len(pts)} survey points"]
    if killed or hurt:
        bits.append(f"{killed} killed · {hurt} injured")
    bits += [words, "src: " + (" · ".join(feeds) if feeds
                               else "no survey service answered")]
    return _finish(fig, ax, geom, title, bits, output)


# ===========================================================================
# PRODUCT 4 — the timeline
# ===========================================================================
def _finish_plain(fig, title, bits, output, mark_ax=None):
    """The save tail for a product that is NOT a map: banner, watermark,
    timestamped name, the ✅ line the GUI and both rotas read.

    Separate from gfswave_maps._finish because that one frames the map axes in
    cyan and writes a geo sidecar, and neither means anything on a bar chart —
    a click on this figure does not land on a lat/lon.

    `mark_ax` says where the watermark goes. Without it, fb_watermark picks
    the biggest axes on the figure and corners the mark inside it — which on a
    map is right and on a bar chart puts the emblem underneath the tallest
    bar. A chart that has somewhere better to put it says so.
    """
    now, now_utc = datetime.now(), datetime.now(timezone.utc)
    sub = "   ·   ".join(list(bits) + [
        f"Plotted {now_utc:%d/%H%MZ} ({now:%I:%M %p %a %b %d %Y})"])
    if fb_banner.banner_enabled():
        fb_banner.draw_top_banner(fig, title, sub, split=False)
    try:
        import fb_watermark
        if mark_ax is not None:
            fb_watermark.draw_map_watermark(mark_ax, frac=0.92, pad_frac=0.05,
                                            corner="br")
        else:
            fb_watermark.draw_fig_watermark(fig)
    except Exception:                                      # noqa: BLE001
        pass
    os.makedirs(os.path.dirname(output) or ".", exist_ok=True)
    base, ext = os.path.splitext(output)
    final = f"{base}_{now_utc:%Y_%m_%d_%H%MZ}{ext or '.png'}"
    fig.savefig(final, dpi=150, facecolor=fig.get_facecolor(), pad_inches=0)
    plt.close(fig)
    print(f"✅ Saved: {final}")
    return final


def render_timeline(args, output):
    label, extent = REGIONS[args.region]
    reps, start, end, words, feed = _fetch(args, extent)
    kinds = _hazards(args)
    print(f"PROGRESS 0.75 {len(reps)} reports", flush=True)

    # Hourly bins across the window. Built from the window rather than from
    # the data so a quiet stretch reads as a gap instead of being closed up.
    hours = max(int((end - start).total_seconds() // 3600), 1)
    edges = [start + timedelta(hours=h) for h in range(hours + 1)]
    present = [k for k in kinds if any(r["kind"] == k for r in reps)]
    stack = {k: np.zeros(hours, int) for k in present}
    for r in reps:
        if not r.get("when") or r["kind"] not in stack:
            continue
        idx = int((r["when"] - start).total_seconds() // 3600)
        if 0 <= idx < hours:
            stack[r["kind"]][idx] += 1

    # A FOOTER BAND, and it earns its space twice. The bars and the ranking
    # take the top of the figure; the strip under them carries the key (which
    # inside the axes covered the tallest bar of the day, every time, because
    # the tallest bar is what a legend's "best" corner avoids last) and the
    # watermark (which fb_watermark otherwise corners inside the biggest axes,
    # i.e. underneath those same bars).
    fig = plt.figure(figsize=(16.0, 8.0), facecolor="#333333")
    ax = fig.add_axes([0.065, 0.20, 0.595, 0.62])
    side = fig.add_axes([0.715, 0.20, 0.255, 0.62])
    for a in (ax, side):
        a.set_facecolor("#2B2B2B")
        for sp in a.spines.values():
            sp.set_color(GLASS_ACCENT)
            sp.set_linewidth(1.2)
        a.tick_params(colors="white", labelsize=9)

    x = np.arange(hours)
    bottom = np.zeros(hours)
    for kind in sorted(present, key=lambda k: fb_lsr.HAZARDS[k]["rank"],
                       reverse=True):
        vals = stack[kind]
        ax.bar(x, vals, bottom=bottom, width=0.92,
               color=fb_lsr.HAZARDS[kind]["color"],
               edgecolor="#0B0D12", linewidth=0.4,
               label=f"{fb_lsr.HAZARDS[kind]['label']}  ({int(vals.sum())})")
        bottom += vals
    # Hour labels every third bar on a day-long window, every bar on a short
    # one: 24 labels under 24 bars is a solid black line, not an axis.
    step = 1 if hours <= 12 else (2 if hours <= 30 else max(hours // 12, 1))
    ax.set_xticks(x[::step])
    ax.set_xticklabels([f"{edges[i]:%H}Z" for i in x[::step]])
    ax.set_xlim(-0.6, hours - 0.4)
    ax.set_ylabel("reports per hour", color="white", fontsize=10)
    ax.grid(axis="y", color="#8FA6FF", alpha=0.22, linestyle=(0, (4, 4)))
    ax.set_axisbelow(True)
    if present:
        leg = fig.legend(loc="lower left", bbox_to_anchor=(0.065, 0.025),
                         ncol=min(len(present), 4), framealpha=0.88,
                         facecolor=GLASS_FILL, edgecolor=GLASS_ACCENT,
                         fontsize=9.5, labelcolor="white", borderpad=0.7,
                         columnspacing=1.6)
        leg.set_zorder(20)
    if bottom.sum() == 0:
        ax.text(0.5, 0.5, "no reports in this window", transform=ax.transAxes,
                ha="center", va="center", color="#9AA3B4", fontsize=15,
                fontweight="bold")

    # The side panel: who carried the day. State for the LSR and SPC feeds,
    # which file one; office for the survey feed, which does not.
    by_state = {}
    field = "state" if any(r.get("state") for r in reps) else "wfo"
    for r in reps:
        key = r.get(field) or "—"
        by_state[key] = by_state.get(key, 0) + 1
    top = sorted(by_state.items(), key=lambda kv: -kv[1])[:12]
    if top:
        names = [k for k, _ in top][::-1]
        vals = [v for _, v in top][::-1]
        side.barh(np.arange(len(names)), vals, color=GLASS_ACCENT, alpha=0.8,
                  edgecolor="#0B0D12", linewidth=0.4)
        side.set_yticks(np.arange(len(names)))
        side.set_yticklabels(names)
        for i, v in enumerate(vals):
            side.text(v, i, f" {v}", va="center", color="white", fontsize=8.5,
                      path_effects=_TEXT_OUTLINE)
        side.set_xlim(0, max(vals) * 1.18)
    side.set_title("by state" if field == "state" else "by office",
                   color="white", fontsize=10, fontweight="bold", pad=6)
    side.grid(axis="x", color="#8FA6FF", alpha=0.22, linestyle=(0, (4, 4)))
    side.set_axisbelow(True)

    peak = int(bottom.max()) if hours and bottom.size else 0
    peak_h = f"{edges[int(bottom.argmax())]:%H}Z" if peak else "—"
    foot = fig.add_axes([0.80, 0.015, 0.17, 0.13])
    foot.set_axis_off()

    title = f"Storm Report Timeline — {label}"
    bits = [f"{len(reps)} reports", f"busiest hour {peak_h} ({peak})", words]
    bits += _valid_bits(start, end, reps, feed)
    return _finish_plain(fig, title, bits, output, mark_ax=foot)


# ===========================================================================
# CLI
# ===========================================================================
RENDERERS = {"reports": render_reports, "density": render_density,
             "tracks": render_tracks, "timeline": render_timeline}


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("product", choices=sorted(RENDERERS))
    p.add_argument("output", nargs="?", help="output PNG (default: OUTPUT_DIR)")
    p.add_argument("--region", default="conus", choices=sorted(REGIONS),
                   help="which box to frame (default: conus)")
    p.add_argument("--source", default="lsr", choices=list(fb_lsr.SOURCES),
                   help="lsr = live Local Storm Reports, spc = SPC's filtered "
                        "convective-day set, dat = NWS damage surveys, "
                        "ntp = the Northern Tornadoes Project's Canadian "
                        "surveys")
    p.add_argument("--hazards", default="severe",
                   help="'severe' (tornado/wind/hail), 'all', or a comma list "
                        f"of: {', '.join(fb_lsr.HAZARDS)}")
    p.add_argument("--day", help="one SPC convective day, YYYYMMDD (12Z–12Z)")
    p.add_argument("--hours", type=int, help="the last N hours (default 24)")
    p.add_argument("--days", type=int, help="the last N calendar days")
    p.add_argument("--min-mag", type=float, dest="min_mag",
                   help="drop reports below this magnitude, in the family's "
                        "own unit (ignored for families that have none)")
    a = p.parse_args(argv)

    # The survey feed has nothing to say about the last six hours, and the
    # tracks product has no other feed to read. Say so rather than drawing an
    # honest-looking empty map.
    if a.product == "tracks" and not (a.day or a.days):
        a.days = a.days or 30
    # A SURVEY FEED HAS NOTHING TO SAY ABOUT THE LAST SIX HOURS. Both of
    # them publish days to weeks after the event, so a rolling window that
    # short can only ever draw an empty map with an honest-looking title.
    if a.source in fb_lsr.SURVEY_SOURCES and not (a.day or a.days):
        a.days = 14

    out = a.output or os.path.join(
        OUTPUT_DIR, f"damage_{a.product}_{a.region}.png")
    try:
        path = RENDERERS[a.product](a, out)
    except SystemExit:
        raise
    except Exception as e:                                 # noqa: BLE001
        log.error("❌ %s failed: %s: %s", a.product, type(e).__name__, e)
        return 1
    return 0 if path else 1


if __name__ == "__main__":
    sys.exit(main())
