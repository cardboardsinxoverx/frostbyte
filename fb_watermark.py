"""FrostByte in-map watermark.

Overlays a ghosted FrostByte emblem inside the imaged area of a product —
bottom-left of the main map/panel axes by default. The asset is pre-baked by
make_watermark.py (icons/new icons/frostbyte_watermark.png); when it's missing
an equivalent is derived on the fly from the full-color emblem PNG, so
distribution copies never hard-fail and never need the SVG toolchain.

Callers keep the import guarded so a missing module can't take a product down:

    try:
        from fb_watermark import draw_map_watermark
    except Exception:
        draw_map_watermark = None
    ...
    if draw_map_watermark:
        draw_map_watermark(ax)

Deliberately dependency-light: PIL + numpy + matplotlib.offsetbox only, all
imported lazily inside the call.
"""

import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_WATERMARK_NAME = 'frostbyte_watermark.png'
_ICON_NAME = 'frostbyte_metoc_icon.png'
_SEARCH_DIRS = [
    os.path.join(_HERE, 'icons', 'new icons'),
    os.path.join(_HERE, 'icons'),
    os.path.join('.', 'icons', 'new icons'),
    os.path.join('.', 'icons'),
]
_FALLBACK_ALPHA = 0.30      # matches make_watermark.py's default opacity
_CACHE = {}

_ALIGN = {'bl': (0, 0), 'br': (1, 0), 'tl': (0, 1), 'tr': (1, 1)}


def _load_rgba(path):
    import numpy as np
    from PIL import Image
    with Image.open(path) as im:
        return np.asarray(im.convert('RGBA'))


def resolve_watermark(alpha=None):
    """RGBA array of the watermark (cached). Prefers the baked asset; falls
    back to alpha-scaling the emblem PNG. `alpha` is an extra opacity
    multiplier on top of the baked-in ghosting. Returns None if no artwork
    can be found/loaded (callers just skip the watermark)."""
    key = round(alpha, 3) if alpha is not None else None
    if key in _CACHE:
        return _CACHE[key]
    import numpy as np
    arr = None
    for name, extra in ((_WATERMARK_NAME, None), (_ICON_NAME, _FALLBACK_ALPHA)):
        for d in _SEARCH_DIRS:
            p = os.path.join(d, name)
            if not os.path.exists(p):
                continue
            try:
                arr = _load_rgba(p)
            except Exception:
                arr = None
                continue
            if extra is not None or alpha is not None:
                mult = (extra if extra is not None else 1.0) * \
                       (alpha if alpha is not None else 1.0)
                arr = arr.astype(np.float32)
                arr[..., 3] *= mult
                arr = np.clip(arr, 0, 255).astype(np.uint8)
            break
        if arr is not None:
            break
    _CACHE[key] = arr
    return arr


def draw_map_watermark(ax, frac=0.10, pad_frac=0.25, corner='bl', alpha=None,
                       zorder=11):
    """Anchor the FrostByte watermark inside `ax` (bottom-left by default).

    frac     -- watermark height as a fraction of the axes height
    pad_frac -- corner padding as a fraction of the watermark height
    corner   -- 'bl' | 'br' | 'tl' | 'tr'
    alpha    -- extra opacity multiplier on the baked ghosting (None = as baked)
    zorder   -- above map data, below the header/badge overlays (12+)

    The anchor is transAxes, so it tracks any later layout shifts; only the
    size is fixed at call time, so call this after the final figure layout.
    Sizing is savefig-dpi independent: OffsetImage draws at data_px * zoom *
    dpi/72 device pixels while the axes spans height_in * dpi, so
    zoom = frac * height_in * 72 / data_px holds at any dpi.
    Never raises; returns the AnnotationBbox, or None if skipped.
    """
    try:
        if ax is None:
            return None
        wm = resolve_watermark(alpha=alpha)
        if wm is None:
            return None
        from matplotlib.offsetbox import OffsetImage, AnnotationBbox
        fig = ax.figure
        if fig is None:
            return None
        try:
            ax.apply_aspect()   # fixed-aspect (Geo)Axes: use the drawn box
        except Exception:
            pass
        pos = ax.get_position()
        fig_w_in, fig_h_in = fig.get_size_inches()
        ax_w_in = max(pos.width * fig_w_in, 1e-6)
        ax_h_in = max(pos.height * fig_h_in, 1e-6)

        zoom = (frac * ax_h_in * 72.0) / wm.shape[0]
        pad_y = pad_frac * frac                       # axes-fraction units
        pad_x = pad_y * (ax_h_in / ax_w_in)           # equal visual padding
        cx, cy = _ALIGN.get(corner, (0, 0))
        xy = (cx + (1 - 2 * cx) * pad_x, cy + (1 - 2 * cy) * pad_y)

        box = AnnotationBbox(
            OffsetImage(wm, zoom=zoom, interpolation='antialiased'),
            xy, xycoords=ax.transAxes, box_alignment=(cx, cy),
            frameon=False, pad=0, zorder=zorder)
        ax.add_artist(box)
        return box
    except Exception:
        return None


def draw_fig_watermark(fig, **kw):
    """Watermark a figure's dominant content axes (largest drawn area) — for
    save hooks that only receive the figure. On single-map products that is
    the map itself; skip axes that are pure chrome (invisible/zero-area)."""
    try:
        best, best_area = None, 0.0
        for a in fig.axes:
            if not a.get_visible():
                continue
            try:
                a.apply_aspect()
            except Exception:
                pass
            p = a.get_position()
            area = p.width * p.height
            if area > best_area:
                best, best_area = a, area
        if best is None:
            return None
        return draw_map_watermark(best, **kw)
    except Exception:
        return None
