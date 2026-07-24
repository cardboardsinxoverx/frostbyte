"""FrostByte — Point Locator basemap.

A bare, styled FrostByte basemap whose only job is to be *clicked*. It carries
the same `<png>.geo.json` georeference sidecar every FrostByte map writes, so the
GUI's click-to-inspect menu (weather briefing / meteogram / GEFS plume / river
gauge / watch a location) works on it exactly like it does on a rendered product
— but you don't have to generate a product first just to get a map to click.

The basemap never changes, so a render is cached under the FrostByte cache dir
and reused on every later call (the cache is checked BEFORE cartopy is imported,
so a reused locator returns almost instantly).

USAGE:
  python3 locator_map.py [region] [--extent W E S N] [--out PNG] [--force]

  region : one of the named presets below (default: conus). Ignored if --extent
           is given. `python3 locator_map.py --list` prints them.
"""
import os
import sys
import glob
import argparse

# Named extents. CONUS + its hydro subregions (kept in sync by eye with
# hydro_maps.REGIONS) plus a whole-world option for picking points overseas
# (meteogram / GEFS plume are global; briefing + river gauge are US-only).
REGIONS = {
    'conus':     dict(extent=[-125, -66, 23, 50],    name='CONUS',      scale='50m'),
    'world':     dict(extent=[-180, 180, -60, 78],   name='World',      scale='110m'),
    'northeast': dict(extent=[-82, -66, 37, 47.5],   name='Northeast',  scale='50m'),
    'southeast': dict(extent=[-92, -75, 24, 37],     name='Southeast',  scale='50m'),
    'midwest':   dict(extent=[-98, -80, 36, 49.5],   name='Midwest',    scale='50m'),
    'splains':   dict(extent=[-107, -90, 25.5, 40],  name='S. Plains',  scale='50m'),
    'west':      dict(extent=[-125, -102, 31, 49.5], name='West',       scale='50m'),
}

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "locator")
except Exception:                                            # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "locator")


def _cached(base):
    """Newest cached locator PNG (with a georeference sidecar) for this base
    name, or None. Checked before importing cartopy so a reuse costs nothing."""
    hits = sorted(glob.glob(base + "_*.png"), reverse=True)
    for p in hits:
        if os.path.exists(p + ".geo.json"):
            return p
    return None


def render(region='conus', extent=None, name=None, scale='50m', output=None):
    """Draw the locator basemap and return the saved PNG path. Heavy imports
    (cartopy, hydro_maps helpers) happen here so a cache hit can skip them."""
    import cartopy.feature as cfeature
    from gfswave_maps import _ocean_figure, _finish, _TEXT_OUTLINE, _LINE_OUTLINE, GLASS_ACCENT

    fig, ax, geom = _ocean_figure(extent)
    # Same palette as hydro_maps._base_map so the locator reads as part of the
    # suite; `scale` drops to 110m for the world view so it stays fast.
    ax.add_feature(cfeature.LAND.with_scale(scale), facecolor='#232a33', zorder=0.5)
    ax.add_feature(cfeature.OCEAN.with_scale(scale), facecolor='#1a2733', zorder=0.4)
    ax.add_feature(cfeature.LAKES.with_scale(scale), facecolor='#1a2733',
                   edgecolor='#3a5566', linewidth=0.4, zorder=0.9)
    ax.add_feature(cfeature.RIVERS.with_scale(scale), edgecolor='#3d6b8a',
                   linewidth=0.6, alpha=0.8, zorder=1.0)
    ax.add_feature(cfeature.STATES.with_scale(scale), edgecolor='#5a6675',
                   linewidth=0.6, zorder=1.5)
    ax.add_feature(cfeature.COASTLINE.with_scale(scale), edgecolor=GLASS_ACCENT,
                   linewidth=0.9, zorder=1.6)
    ax.add_feature(cfeature.BORDERS.with_scale(scale), edgecolor=GLASS_ACCENT,
                   linewidth=0.8, zorder=1.6)
    gl = ax.gridlines(draw_labels=True, alpha=0.35, color='#8FA6FF',
                      linestyle=(0, (4, 4)), linewidth=0.5, zorder=2,
                      path_effects=_LINE_OUTLINE)
    gl.top_labels = gl.right_labels = False
    gl.xlabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}
    gl.ylabel_style = {'size': 9, 'color': 'white', 'path_effects': _TEXT_OUTLINE}

    title = f"Point Locator — {name or region}"
    bits = ["Click anywhere on the map to pick a point",
            "→ weather briefing · meteogram · GEFS plume · river gauge · watch"]
    out = output or os.path.join(CACHE_DIR, f"{region}_locator.png")
    return _finish(fig, ax, geom, title, bits, out, byline_below=True)


def build(region='conus', extent=None, output=None, force=False):
    """Return a locator PNG path, reusing a cached render unless forced."""
    r = REGIONS.get(region, REGIONS['conus'])
    ext = extent or r['extent']
    name = r['name'] if extent is None else None
    scale = r['scale'] if extent is None else '50m'
    base = os.path.splitext(output)[0] if output else \
        os.path.join(CACHE_DIR, f"{region}_locator")
    if not force:
        hit = _cached(base)
        if hit:
            print(f"✅ Saved: {hit}")
            return hit
    os.makedirs(os.path.dirname(base) or '.', exist_ok=True)
    return render(region=region, extent=ext, name=name, scale=scale,
                  output=(base + ".png"))


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte clickable point-locator basemap.")
    p.add_argument('region', nargs='?', default='conus',
                   help="named preset (default: conus); see --list")
    p.add_argument('--extent', nargs=4, type=float, metavar=('W', 'E', 'S', 'N'),
                   help="explicit lon/lat box (overrides region)")
    p.add_argument('--out', default=None, help="output PNG path")
    p.add_argument('--force', action='store_true', help="rebuild even if cached")
    p.add_argument('--list', action='store_true', help="list region presets and exit")
    args = p.parse_args(argv)
    if args.list:
        for k, v in REGIONS.items():
            print(f"  {k:10s} {str(v['extent']):26s} {v['name']}")
        return
    build(region=args.region, extent=args.extent, output=args.out, force=args.force)


if __name__ == '__main__':
    main()
