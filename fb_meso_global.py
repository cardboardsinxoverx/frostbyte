#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
The global wind field as DATA — the blend without the chart.

Why this exists
---------------
The stitched globe runs 29 regional engines serially and captures each one's
rendered chart: half an hour, most of it matplotlib. The timings in
fb_meso_web's docstring were measured on exactly the frame this module now
serves:

    computing the blended global field .......  2.5 min
    matplotlib rasterizing it ................ 17+ min, never finished

This module is the top line without the bottom one. It points the engine at
us_weather_maps' `global` sector — the SAME tier ladder the drawn world chart
uses (GFS 0.25 base, ICON 13 km across the frame, ICON-EU at 6.5 km over its
own box, the NAM 3 km nest over CONUS; see test_global_blend.py for the rules
that ladder pins) — runs the blend, and hands the grid straight to the
browser-side viewer. The browser paints the isotach ramp and answers hover
queries from the array; nothing is rasterized in Python at all.

The jet CORES ride along: weather_maps.jet_core_analysis is the compute half
of the chart's own jet block — same classification, same vortex gates, same
gradient-wind scaling, one body with two callers — so the maxima starred on
this view are exactly the ones the drawn chart would star. What stays behind
is the traced AXES: each axis is a streamline integration through the chart's
matplotlib field, minutes apiece on a world frame, so the stitch remains the
view with axes on it and this is the view that exists minutes after you ask.
"""

import logging

import numpy as np

import fb_meso_web

GLOBAL_TILE_NAME = "Global"


def _height_lines(grid_x, grid_y, hgt, level_pa):
    """The chart's own dam ladder, traced as polylines for the viewer.

    The levels come from weather_maps.upper_air_height_levels — the SAME
    ladder draw_isobars contours on the drawn chart — and the tracing runs on
    the wire-thinned grid, so the lines carry exactly the detail the shipped
    field can answer for. contourpy is matplotlib's own contour engine
    called directly: geometry out, nothing rasterized."""
    import contourpy
    import weather_maps as wm
    levels = wm.upper_air_height_levels(level_pa)
    if levels is None or hgt is None:
        return []
    sx, sy = fb_meso_web._thin(grid_x, grid_y, fb_meso_web.WIRE_STEP_DEG)
    gx = np.asarray(grid_x)[::sy, ::sx]
    gy = np.asarray(grid_y)[::sy, ::sx]
    dam = np.asarray(hgt, dtype="float64")[::sy, ::sx] / 10.0
    cg = contourpy.contour_generator(gx, gy, np.ma.masked_invalid(dam))
    out = []
    for lvl in levels:
        for seg in cg.lines(float(lvl)):
            seg = np.asarray(seg)
            if seg.shape[0] < 4:
                continue                    # grid-cell specks, not contours
            # Every 2nd vertex, keeping the true endpoint: the line follows
            # a half-degree grid, so this halves the payload for a bend the
            # eye cannot see at any zoom the viewer offers.
            pts = seg[::2]
            if not np.array_equal(pts[-1], seg[-1]):
                pts = np.vstack([pts, seg[-1]])
            out.append({"dam": float(lvl), "pts": pts.tolist()})
    return out


def build_tile(level_pa):
    """The blended global field at `level_pa`, as one fb_meso_web data tile.

    Holds the ENGINE: weather_maps' module globals are re-pointed for the
    global sector and restored via reset_engine on every exit path — callers
    serialize this against chart renders exactly as they do the stitch.

    Raises rather than returning a placeholder when the blend comes back
    empty: a bare "no field" error surfaces on the panel's status line, and a
    calm-looking fabricated field would not.
    """
    import weather_maps as wm
    import us_weather_maps as us

    wm.reset_engine()
    try:
        # The adapter's own re-target, not a copy of it: apply_sector sets the
        # extent and sector identity, _apply_region_patches points the
        # fetchers at GFS and hangs the global tier ladder (ICON-EU + NAM
        # nest) on UA_EXTRA_TIERS. One source of what "global" means.
        us.apply_sector(us.GLOBAL_SECTOR)
        us._apply_region_patches()
        grid_x, grid_y, hgt, u, v, _temp, _rh = wm.blend_upper_air_models(
            level_pa, list(wm.EXTENT))
        if grid_x is None or u is None or v is None:
            raise RuntimeError(
                "the global blend produced no field (upstream models "
                "unavailable)")

        # The chart's own jet analysis, through the shared compute seam.
        # The classification wants the 500-hPa temperature, which is a
        # second blend — the same second fetch the drawn chart makes. Its
        # failure degrades to a field without stars rather than no field:
        # partial truth drawn plainly beats an error for the half that
        # worked (the stitch's skipped-region rule, applied to a fetch).
        cores = []
        if level_pa in (30000, 20000):
            temp_500 = None
            try:
                t5 = wm.blend_upper_air_models(50000, list(wm.EXTENT))
                temp_500 = t5[5] if t5 is not None else None
            except Exception:                                  # noqa: BLE001
                logging.warning("global field: 500-hPa temperature blend "
                                "failed; cores unclassified, so unmarked")
            if temp_500 is not None:
                jca = wm.jet_core_analysis(grid_x, grid_y, hgt, u, v,
                                           temp_500, level_pa)
                cores = [{"lon": c["lon"], "lat": c["lat"], "kt": c["kt"],
                          "cls": wm.JET_CLASS_NAMES.get(c["cls"], ""),
                          "superposed": bool(c.get("superposed", False))}
                         for c in jca["cores"]]

        # NOT _UA_SOURCE_TAG: the engine's tag names the LAST tier blended
        # over the base ("NAM 3 km/GFS"), which is the truth over the nest
        # and the wrong claim over Africa. A global tile answers for the
        # whole planet, so it names the whole ladder.
        src = "GFS 0.25° · ICON-EU + NAM 3 km where they reach"
        logging.info("global field: %s at %d mb ready, %d jet core(s) "
                     "(last tier tag: %s)", src, level_pa // 100,
                     len(cores), getattr(wm, "_UA_SOURCE_TAG", ""))
        return fb_meso_web.tile(grid_x, grid_y, u, v,
                                name=GLOBAL_TILE_NAME, source=src,
                                cores=cores,
                                hgt_lines=_height_lines(grid_x, grid_y,
                                                        hgt, level_pa))
    finally:
        wm.reset_engine()


def emit(out_dir, level_pa, tile=None):
    """Write the global viewer for `level_pa` into `out_dir`; returns the path.

    Named global_<mb>mb so it sits beside stitched_<mb>mb in the same dated
    globe/ folder without ever colliding with it — they are different claims
    about the same air, and both deserve to exist at once.
    """
    if tile is None:
        tile = build_tile(level_pa)
    from datetime import datetime, timezone
    mb = level_pa // 100
    return fb_meso_web.emit(
        out_dir, f"global_{mb}mb", [tile],
        meta={"title": f"Global {mb} mb Wind",
              "source": f"{tile.get('source', '')} field · "
                        f"jet axes ride the stitch",
              "valid": datetime.now(timezone.utc).strftime("%d %b %Y %HZ")})
