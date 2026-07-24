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
#
# SPC mesoscale sectors — the same 11 zoom rectangles SPC uses on its Mesoscale
# Analysis page, extents kept in sync with weather_maps.SPC_SECTORS. Ordered
# roughly NW -> SE for the GUI submenu. `counties` per region controls the
# US county overlay (metpy USCOUNTIES scale, or None to skip): on for CONUS and
# every (US) sector, finer on the sector zooms; off for World.
SPC_SECTORS = [
    ('nw',      'Pacific Northwest', [-129.00, -100.75, 36.75, 52.00]),
    ('sw',      'Southwest',         [-126.75, -100.50, 27.75, 43.75]),
    ('gb',      'Great Basin',       [-121.75,  -99.50, 33.75, 47.50]),
    ('nplains', 'Northern Plains',   [-110.50,  -83.50, 38.00, 51.00]),
    ('cplains', 'Central Plains',    [-108.50,  -86.00, 31.75, 44.00]),
    ('splains', 'Southern Plains',   [-110.00,  -85.00, 25.25, 39.50]),
    ('mw',      'Midwest',           [-102.50,  -79.50, 32.75, 46.00]),
    ('gl',      'Great Lakes',       [ -96.75,  -74.00, 38.25, 50.50]),
    ('ne',      'Northeast',         [ -89.75,  -64.00, 36.50, 51.75]),
    ('ec',      'East Central',      [ -92.75,  -71.00, 30.00, 44.00]),
    ('se',      'Southeast',         [ -97.25,  -76.50, 24.25, 38.50]),
]

REGIONS = {
    'conus': dict(extent=[-125, -66, 23, 50],  name='CONUS', scale='50m', counties='20m'),
    'world': dict(extent=[-180, 180, -60, 78], name='World', scale='110m', counties=None),
}
for _k, _name, _ext in SPC_SECTORS:                          # US-scale zooms: finer counties
    REGIONS[_k] = dict(extent=_ext, name=_name, scale='50m', counties='5m')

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


def render(region='conus', extent=None, name=None, scale='50m', counties=None,
           output=None):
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
    # US county lines (metpy; downloads + caches on first use). Under the state
    # lines and fainter, so they read as a locating grid, not a competing layer.
    if counties:
        try:
            from metpy.plots import USCOUNTIES
            ax.add_feature(USCOUNTIES.with_scale(counties), facecolor='none',
                           edgecolor='#46536a', linewidth=0.25, alpha=0.6, zorder=1.3)
        except Exception as _ce:                             # noqa: BLE001
            print(f"[locator] county lines unavailable ({type(_ce).__name__}); skipping.")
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
    counties = '20m' if extent is not None else r.get('counties')
    base = os.path.splitext(output)[0] if output else \
        os.path.join(CACHE_DIR, f"{region}_locator")
    if not force:
        hit = _cached(base)
        if hit:
            print(f"✅ Saved: {hit}")
            return hit
    os.makedirs(os.path.dirname(base) or '.', exist_ok=True)
    return render(region=region, extent=ext, name=name, scale=scale,
                  counties=counties, output=(base + ".png"))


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
