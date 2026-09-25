#!/usr/bin/env python3
"""Build the FrostByte watermark asset from the METOC emblem.

Derives `frostbyte_watermark.png` from `frostbyte_metoc_icon.png` (same
directory): the emblem cropped to its visible extent, resized, and ghosted so
it can sit over map/satellite imagery without hiding data. Products overlay
it through fb_watermark.draw_map_watermark(); if the baked asset is missing,
fb_watermark derives an equivalent on the fly, so this script only needs to be
re-run when the emblem artwork or the watermark styling changes.

Styles:
  color (default) -- the full-color emblem with its alpha scaled down; reads
                     as the real logo on both dark maps and bright imagery.
  ghost           -- a white monochrome version (classic broadcast bug),
                     luminance-shaped alpha; for use over busy color imagery.

Usage:
  python make_watermark.py                # color, opacity 0.30, 512 px
  python make_watermark.py --style ghost --alpha 0.25 --px 512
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
import os

import numpy as np
from PIL import Image

HERE = _fb_sources.ROOT
SRC_CANDIDATES = [
    os.path.join(HERE, 'icons', 'new icons', 'frostbyte_metoc_icon.png'),
    os.path.join(HERE, 'icons', 'frostbyte_metoc_icon.png'),
]
OUT_NAME = 'frostbyte_watermark.png'


def find_source():
    for p in SRC_CANDIDATES:
        if os.path.exists(p):
            return p
    raise SystemExit("frostbyte_metoc_icon.png not found in icons/new icons "
                     "or icons/ -- nothing to build the watermark from.")


def crop_to_alpha(arr, pad_frac=0.02):
    """Trim transparent margins so sizing math is about the visible emblem."""
    alpha = arr[..., 3]
    rows = np.where(alpha.max(axis=1) > 8)[0]
    cols = np.where(alpha.max(axis=0) > 8)[0]
    if not len(rows) or not len(cols):
        return arr
    pad = int(round(pad_frac * max(arr.shape[:2])))
    r0, r1 = max(rows[0] - pad, 0), min(rows[-1] + 1 + pad, arr.shape[0])
    c0, c1 = max(cols[0] - pad, 0), min(cols[-1] + 1 + pad, arr.shape[1])
    return arr[r0:r1, c0:c1]


def build(style='color', alpha=0.30, px=512):
    src = find_source()
    arr = np.asarray(Image.open(src).convert('RGBA')).astype(np.float32)
    arr = crop_to_alpha(arr)

    if style == 'ghost':
        lum = (0.299 * arr[..., 0] + 0.587 * arr[..., 1] + 0.114 * arr[..., 2]) / 255.0
        arr[..., :3] = 255.0
        # Bright strokes carry the mark; dark fills fade almost out.
        arr[..., 3] *= (0.18 + 0.82 * lum) * alpha
    else:
        arr[..., 3] *= alpha

    out = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))
    if px and max(out.size) > px:
        scale = px / max(out.size)
        out = out.resize((max(1, round(out.size[0] * scale)),
                          max(1, round(out.size[1] * scale))), Image.LANCZOS)

    out_path = os.path.join(os.path.dirname(src), OUT_NAME)
    out.save(out_path)
    print(f"watermark: {out_path}  {out.size[0]}x{out.size[1]}  "
          f"style={style} alpha={alpha}")
    return out_path


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--style', choices=['color', 'ghost'], default='color')
    ap.add_argument('--alpha', type=float, default=0.30,
                    help='overall watermark opacity (0-1, default 0.30)')
    ap.add_argument('--px', type=int, default=512,
                    help='max output dimension in pixels (default 512)')
    args = ap.parse_args()
    build(style=args.style, alpha=args.alpha, px=args.px)
