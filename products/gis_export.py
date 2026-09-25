"""FrostByte — GIS export (GeoTIFF + KMZ + world file) from a rendered map.

Turns any FrostByte map that carries a `<png>.geo.json` georeference sidecar
(written by gfswave_maps._write_geo_sidecar) into GIS-ready overlays. It crops
the styled map to its geographic axes box — dropping the title plate, colorbar
and frame — and wraps the result with georeferencing:

  GeoTIFF  EPSG:4326 RGB raster for QGIS / ArcGIS (rasterio; skipped if absent).
  KMZ      Google-Earth GroundOverlay (cropped PNG + KML LatLonBox, zipped).
  World    Plain cropped PNG + ESRI world file (.pgw) + .prj (QGIS fallback).

The styled map itself becomes the raster overlay, so there is no per-product
data plumbing — anything with a sidecar exports. Every _finish-family product
(snow, hydrology, waves, anomaly, SST) qualifies; more as sidecars spread.

USAGE:  python3 gis_export.py <map.png> [--format all|tif|kmz|world] [--outdir D]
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
import json
import zipfile
import logging
import argparse

import numpy as np
from PIL import Image

log = logging.getLogger("gis_export")

WGS84_WKT = (
    'GEOGCS["WGS 84",DATUM["WGS_1984",SPHEROID["WGS 84",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["degree",0.0174532925199433]]'
)


def load_sidecar(png_path):
    """Return the georeference dict for a PNG, or raise if it has no sidecar."""
    side = png_path + ".geo.json"
    if not os.path.exists(side):
        raise FileNotFoundError(
            f"No georeference sidecar for {os.path.basename(png_path)} "
            f"(expected {os.path.basename(side)}). This product isn't "
            f"GIS-exportable yet.")
    with open(side) as f:
        meta = json.load(f)
    if meta.get('proj') != 'platecarree':
        raise ValueError(f"Unsupported projection for GIS export: {meta.get('proj')}")
    return meta


def crop_to_axes(png_path, meta):
    """Crop the rendered map to just its geographic axes box, returning
    (PIL.Image RGB, (west, east, south, north)). The saved image may differ in
    size from the sidecar's nominal render (rare), so scale the pixel box to the
    actual image before cropping."""
    img = Image.open(png_path).convert("RGB")
    W, H = img.size
    sw, sh = meta['image_w'], meta['image_h']
    l, t, r, b = meta['axes_px']
    if (W, H) != (sw, sh):                       # scale box to the real image
        fx, fy = W / sw, H / sh
        l, r, t, b = l * fx, r * fx, t * fy, b * fy
    box = (int(round(l)), int(round(t)), int(round(r)), int(round(b)))
    crop = img.crop(box)
    west, east, south, north = meta['extent']
    return crop, (west, east, south, north)


def export_geotiff(png_path, out_path, meta):
    """Write an EPSG:4326 RGB GeoTIFF of the cropped map. Returns the path, or
    None if rasterio isn't installed."""
    try:
        import rasterio
        from rasterio.transform import from_bounds
    except Exception:
        log.info("rasterio not available — skipping GeoTIFF")
        return None
    crop, (west, east, south, north) = crop_to_axes(png_path, meta)
    arr = np.asarray(crop)                        # (H, W, 3) uint8
    h, w = arr.shape[:2]
    transform = from_bounds(west, south, east, north, w, h)
    with rasterio.open(out_path, 'w', driver='GTiff', height=h, width=w,
                       count=3, dtype='uint8', crs='EPSG:4326',
                       transform=transform, photometric='RGB',
                       compress='deflate') as dst:
        for i in range(3):
            dst.write(arr[:, :, i], i + 1)
    return out_path


def export_kmz(png_path, out_path, meta):
    """Write a Google-Earth KMZ GroundOverlay (cropped PNG + KML), zipped."""
    crop, (west, east, south, north) = crop_to_axes(png_path, meta)
    name = os.path.splitext(os.path.basename(out_path))[0]
    kml = f"""<?xml version="1.0" encoding="UTF-8"?>
<kml xmlns="http://www.opengis.net/kml/2.2">
  <GroundOverlay>
    <name>{name}</name>
    <description>FrostByte GIS export</description>
    <Icon><href>overlay.png</href></Icon>
    <LatLonBox>
      <north>{north:.8f}</north>
      <south>{south:.8f}</south>
      <east>{east:.8f}</east>
      <west>{west:.8f}</west>
      <rotation>0</rotation>
    </LatLonBox>
  </GroundOverlay>
</kml>
"""
    import io
    pbuf = io.BytesIO()
    crop.save(pbuf, format='PNG')
    with zipfile.ZipFile(out_path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('doc.kml', kml)
        z.writestr('overlay.png', pbuf.getvalue())
    return out_path


def export_worldfile(png_path, out_path, meta):
    """Write the cropped PNG + an ESRI world file (.pgw) + .prj — a
    dependency-free path any GIS can read."""
    crop, (west, east, south, north) = crop_to_axes(png_path, meta)
    w, h = crop.size
    crop.save(out_path)
    a = (east - west) / w                          # x pixel size
    e = -(north - south) / h                       # y pixel size (negative: N->S)
    c = west + a / 2.0                             # center of upper-left pixel
    f = north + e / 2.0
    base = os.path.splitext(out_path)[0]
    with open(base + '.pgw', 'w') as fh:
        fh.write(f"{a:.10f}\n0.0\n0.0\n{e:.10f}\n{c:.10f}\n{f:.10f}\n")
    with open(base + '.prj', 'w') as fh:
        fh.write(WGS84_WKT)
    return out_path


def export_all(png_path, outdir=None, formats=('tif', 'kmz', 'world')):
    """Export the requested formats for one map. Returns {fmt: path} for those
    that succeeded."""
    meta = load_sidecar(png_path)
    base = os.path.splitext(os.path.basename(png_path))[0]
    outdir = outdir or os.path.dirname(os.path.abspath(png_path))
    os.makedirs(outdir, exist_ok=True)
    out = {}
    if 'tif' in formats:
        p = export_geotiff(png_path, os.path.join(outdir, base + '.tif'), meta)
        if p:
            out['tif'] = p
    if 'kmz' in formats:
        out['kmz'] = export_kmz(png_path, os.path.join(outdir, base + '.kmz'), meta)
    if 'world' in formats:
        out['world'] = export_worldfile(
            png_path, os.path.join(outdir, base + '_geo.png'), meta)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte GIS export (GeoTIFF/KMZ/world).")
    p.add_argument('png', help="rendered FrostByte map (must have a .geo.json sidecar)")
    p.add_argument('--format', default='all', choices=['all', 'tif', 'kmz', 'world'])
    p.add_argument('--outdir', default=None)
    args = p.parse_args(argv)
    fmts = ('tif', 'kmz', 'world') if args.format == 'all' else (args.format,)
    try:
        out = export_all(args.png, outdir=args.outdir, formats=fmts)
    except (FileNotFoundError, ValueError) as e:
        print(f"❌ {e}", flush=True)
        sys.exit(2)
    for fmt, path in out.items():
        print(f"✅ Saved {fmt.upper()}: {path}", flush=True)
    if not out:
        print("❌ Nothing exported (no writer available for requested format).",
              flush=True)
        sys.exit(2)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
