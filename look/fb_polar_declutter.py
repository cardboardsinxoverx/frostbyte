# -*- coding: utf-8 -*-
"""Keep the round polar charts' lettering off itself.

arctic_polar.py and antarctica_polar.py draw on a DISC inscribed in a square
axes, and three things the rectangular sector charts get for free go wrong
there (Evan, 2026-09-21, on the Arctic 300 mb jet chart):

* Contour labels are placed over the whole square, so some land in the four
  corners OUTSIDE the circle -- on the rim's longitude labels, in the header,
  half-cut at the rim. The data really does run out there; the map does not.
* weather_maps.place_map_label dodges in DEGREES of lon/lat. On a polar
  stereographic disc a degree of longitude shrinks to nothing near the pole,
  so its four diagonal offsets barely move a tag and jet-max tags stack on
  each other ("PFJ 76 kt" over "PFJ 111 kt").
* A legend at loc='lower right' of the square axes sits over the rim and the
  longitude label there.

Everything here works in DISPLAY pixels against the drawn disc, which is the
only space where "overlaps" means what the reader sees.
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
import numpy as np
import cartopy.crs as ccrs
from matplotlib.transforms import Bbox

# Tags try these offsets (points) in order: the four diagonals the sector
# charts use, then the four sides, then the diagonals again further out.
_NEAR, _FAR = 7, 16
_CANDS = ([(sx * _NEAR, sy * _NEAR, 'left' if sx > 0 else 'right',
            'bottom' if sy > 0 else 'top')
           for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1))]
          + [(_FAR, 0, 'left', 'center'), (-_FAR, 0, 'right', 'center'),
             (0, _FAR, 'center', 'bottom'), (0, -_FAR, 'center', 'top')]
          + [(sx * _FAR * 1.4, sy * _FAR * 1.4, 'left' if sx > 0 else 'right',
              'bottom' if sy > 0 else 'top')
             for sx, sy in ((1, 1), (-1, 1), (1, -1), (-1, -1))])
_PAD = 2.0          # px of halo around a text's own box (the black outline)


def _renderer(fig):
    return fig.canvas.get_renderer()


def _disc(ax):
    """(cx, cy, r) of the drawn circle in display pixels."""
    b = ax.get_window_extent(_renderer(ax.figure))
    return (b.x0 + b.x1) / 2.0, (b.y0 + b.y1) / 2.0, min(b.width, b.height) / 2.0


def _box(t, r):
    # An Annotation with annotation_clip=True measures as a 1x1 box until the
    # figure has been drawn: its "is the point on the axes" test reads the
    # GeoAxes boundary patch, which cartopy only sets up at draw time. The
    # station names are exactly such annotations, so measure with it off.
    clip = getattr(t, 'get_annotation_clip', None)
    prev = clip() if clip else None
    if clip:
        t.set_annotation_clip(False)
    try:
        return t.get_window_extent(r).expanded(1.0, 1.0).padded(_PAD)
    finally:
        if clip:
            t.set_annotation_clip(prev)


def _inside(b, disc, margin=3.0):
    cx, cy, rad = disc
    lim = rad - margin
    return all(np.hypot(x - cx, y - cy) <= lim
               for x, y in ((b.x0, b.y0), (b.x0, b.y1), (b.x1, b.y0), (b.x1, b.y1)))


def _area(a, b):
    w = min(a.x1, b.x1) - max(a.x0, b.x0)
    h = min(a.y1, b.y1) - max(a.y0, b.y0)
    return w * h if w > 0 and h > 0 else 0.0


def _contour_labels(ax):
    out = []
    for c in ax.collections:
        out.extend(getattr(c, 'labelTexts', None) or ())
    return out


def place_tags(ax, items, fontsize=10, zorder=5.3, marker_px=None):
    """Stamp point tags that dodge each other, the stars they name, and every
    label already on the disc, and that stay wholly inside the circle.

    items: iterable of (lon, lat, text, color, path_effects). Returns the
    Annotation artists placed."""
    fig = ax.figure
    r = _renderer(fig)
    disc = _disc(ax)
    to_px = ccrs.PlateCarree()._as_mpl_transform(ax)
    items = list(items)
    # The stars themselves are obstacles: a 17 pt marker is ~24 px at 100 dpi.
    half = marker_px if marker_px is not None else 17 * fig.dpi / 72.0 / 2.0
    taken = []
    for lon, lat, *_ in items:
        x, y = to_px.transform((lon, lat))
        taken.append(Bbox([[x - half, y - half], [x + half, y + half]]))
    clabels = set(map(id, _contour_labels(ax)))
    for t in ax.texts:
        if id(t) in clabels or not t.get_visible() or not t.get_text().strip():
            continue
        taken.append(_box(t, r))
    placed = []
    cx, cy, rad = disc
    for lon, lat, text, color, effects in items:
        # A core out at the rim has its star clipped away by the circle; a tag
        # moved inward to fit would name nothing on the chart.
        x, y = to_px.transform((lon, lat))
        if np.hypot(x - cx, y - cy) > rad:
            continue
        best = None
        for dx, dy, ha, va in _CANDS:
            a = ax.annotate(text, xy=(lon, lat), xycoords=to_px,
                            xytext=(dx, dy), textcoords='offset points',
                            ha=ha, va=va, color=color, fontsize=fontsize,
                            fontweight='bold', zorder=zorder, clip_on=False,
                            path_effects=effects,
                            annotation_clip=False)
            b = _box(a, r)
            if not _inside(b, disc):
                a.remove()
                continue
            hit = sum(_area(b, o) for o in taken)
            if best is None or hit < best[0]:
                if best is not None:
                    best[1].remove()
                best = (hit, a, b)
            else:
                a.remove()
            if hit == 0:
                break
        if best is None:
            continue      # nowhere inside the disc: the star speaks alone
        taken.append(best[2])
        placed.append(best[1])
    ax._fb_tags = getattr(ax, '_fb_tags', []) + placed
    return placed


def drop_stray_labels(ax, names=()):
    """Remove contour labels that are not wholly inside the disc, or that sit
    on any other lettering (rim and ring labels, tags, station names, or a
    contour label kept before them). A station NAME (`names`) that sits on a
    tag from place_tags yields to it: the analysis outranks the gazetteer.
    Returns how many labels were hidden."""
    fig = ax.figure
    r = _renderer(fig)
    disc = _disc(ax)
    tags = [_box(t, r) for t in getattr(ax, '_fb_tags', ())]
    hidden = 0
    for t in names:
        if t.get_visible() and any(_area(_box(t, r), o) for o in tags):
            t.set_visible(False)
            hidden += 1
    clabels = _contour_labels(ax)
    ids = set(map(id, clabels))
    fixed = [_box(t, r) for t in ax.texts
             if id(t) not in ids and t.get_visible() and t.get_text().strip()]
    fixed += [_box(t, r) for t in fig.texts
              if t.get_visible() and t.get_text().strip()]
    kept = []
    for t in clabels:
        if not t.get_visible() or not t.get_text().strip():
            continue
        b = _box(t, r)
        if (not _inside(b, disc) or any(_area(b, o) for o in fixed)
                or any(_area(b, o) for o in kept)):
            t.set_visible(False)
            hidden += 1
        else:
            kept.append(b)
    return hidden


def corner_legend(fig, cbar_top, gap=0.008):
    """Legend kwargs for the figure's lower-right corner, sitting on the
    colorbar row's top edge (`cbar_top`, figure fraction): the one corner of
    the square figure the disc and its rim labels leave empty."""
    return dict(loc='lower right', bbox_to_anchor=(1.0 - gap, cbar_top + gap),
                bbox_transform=fig.transFigure)
