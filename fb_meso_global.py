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

What this deliberately does NOT carry (yet): the jet classification, cores
and axes. That analysis lives inline in weather_maps' drawing block, coupled
to its matplotlib axes — the tested meteorology stays THERE rather than being
re-implemented here to drift (the same rule fb_meso_web states for JS). Until
that block grows a compute/draw seam, the stitch is the view with jet axes on
it, and this is the view that exists three minutes after you ask.
"""

import logging

import fb_meso_web

GLOBAL_TILE_NAME = "Global"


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
        grid_x, grid_y, _hgt, u, v, _temp, _rh = wm.blend_upper_air_models(
            level_pa, list(wm.EXTENT))
        if grid_x is None or u is None or v is None:
            raise RuntimeError(
                "the global blend produced no field (upstream models "
                "unavailable)")
        src = getattr(wm, "_UA_SOURCE_TAG", "") or "GFS"
        logging.info("global field: %s blend at %d mb ready",
                     src, level_pa // 100)
        return fb_meso_web.tile(grid_x, grid_y, u, v,
                                name=GLOBAL_TILE_NAME, source=src)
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
