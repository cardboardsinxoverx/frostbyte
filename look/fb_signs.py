"""FHWA Standard Highway Signs route-marker artwork, rendered to icons.

The shields FrostByte used to stamp were drawn by hand in matplotlib: close to
an Interstate marker, but not the real thing -- wrong crown curve, wrong
proportions, and one shape doing duty for 2- and 3-digit numbers.

These are the real ones. The path data below is the sign-face geometry from the
FHWA *Standard Highway Signs* book (2004 English edition, Guide Signs chapter):

    M1-1  Interstate route marker   (guide.pdf p. 3-1)
    M1-4  U.S. route marker         (guide.pdf p. 3-4)

lifted from the vector art in that PDF, normalized into a unit box with y up,
and kept in source rather than as a bundled asset so the installer has one less
file to ship. FHWA sign designs are US Government work in the public domain.
Sign colors are the ones in the drawings: Interstate blue 0/125/194 and crown
red 217/38/28, both from the artwork's own fill values.

    img, meta = shield_image('interstate')     # RGBA array + numeral placement
    ax.text(x, y + meta['num_dy'] * h, '75', color=meta['num_color'], ...)

`num_dy` is the numeral's offset from the icon CENTER as a fraction of the icon
height (the Interstate number rides low, under the red crown; the U.S. number
sits dead centre), and `num_frac` is the numeral cap height as a fraction of the
icon height, so a caller can size text to the shield instead of guessing.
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

import io
import logging
import re

import numpy as np

# --- Sign colors, straight from the FHWA artwork's fill values --------------
INTERSTATE_BLUE = '#007DC2'
INTERSTATE_RED = '#D9261C'
SIGN_WHITE = '#FFFFFF'
SIGN_BLACK = '#1A1917'

M1_1_OUTLINE = (
    "M 0.4998 0.0000 C 0.2117 0.0586 0.0000 0.3174 0.0000 0.6128 C 0.0000 "
    "0.7519 0.0481 0.8926 0.1336 1.0000 C 0.1897 0.9829 0.2559 0.9728 "
    "0.3169 0.9728 C 0.3779 0.9728 0.4438 0.9825 0.5000 0.9996 C 0.5562 "
    "0.9825 0.6221 0.9728 0.6831 0.9728 C 0.7441 0.9728 0.8103 0.9829 "
    "0.8664 1.0000 C 0.9519 0.8926 1.0000 0.7519 1.0000 0.6128 C 1.0000 "
    "0.3174 0.7879 0.0586 0.4998 0.0000 Z M 0.4998 0.0000 "
)

M1_1_BLUE = (
    "M 0.1949 0.1955 L 0.1777 0.2141 L 0.1612 0.2334 L 0.1456 0.2533 L "
    "0.1308 0.2739 L 0.1169 0.2951 L 0.1039 0.3169 L 0.0918 0.3392 L "
    "0.0806 0.3621 L 0.0703 0.3854 L 0.0611 0.4092 L 0.0528 0.4334 L "
    "0.0456 0.4581 L 0.0394 0.4831 L 0.0343 0.5084 L 0.0303 0.5341 L "
    "0.0274 0.5601 L 0.0256 0.5863 L 0.0250 0.6129 L 0.0255 0.6378 L "
    "0.0271 0.6628 L 0.0298 0.6878 L 0.0335 0.7127 L 0.0382 0.7374 L "
    "0.0444 0.7667 L 0.9556 0.7667 L 0.9618 0.7374 L 0.9665 0.7127 L "
    "0.9702 0.6878 L 0.9729 0.6628 L 0.9745 0.6378 L 0.9750 0.6129 L "
    "0.9744 0.5863 L 0.9726 0.5601 L 0.9697 0.5341 L 0.9657 0.5084 L "
    "0.9606 0.4831 L 0.9544 0.4581 L 0.9471 0.4334 L 0.9389 0.4092 L "
    "0.9296 0.3854 L 0.9193 0.3621 L 0.9081 0.3392 L 0.8960 0.3169 L "
    "0.8829 0.2951 L 0.8690 0.2739 L 0.8542 0.2534 L 0.8386 0.2334 L "
    "0.8221 0.2141 L 0.8049 0.1955 L 0.7869 0.1777 L 0.7682 0.1605 L "
    "0.7488 0.1442 L 0.7286 0.1287 L 0.7078 0.1140 L 0.6864 0.1002 L "
    "0.6644 0.0873 L 0.6417 0.0753 L 0.6185 0.0643 L 0.5948 0.0543 L "
    "0.5705 0.0452 L 0.5457 0.0373 L 0.5205 0.0303 L 0.4998 0.0256 L "
    "0.4791 0.0303 L 0.4539 0.0373 L 0.4291 0.0452 L 0.4048 0.0543 L "
    "0.3811 0.0643 L 0.3579 0.0753 L 0.3353 0.0873 L 0.3133 0.1002 L "
    "0.2919 0.1140 L 0.2711 0.1287 L 0.2510 0.1442 L 0.2315 0.1605 L "
    "0.2128 0.1776 "
)

M1_1_RED = (
    "M 0.0523 0.7917 L 0.0584 0.8102 L 0.0670 0.8337 L 0.0766 0.8569 L "
    "0.0872 0.8796 L 0.0986 0.9018 L 0.1109 0.9235 L 0.1242 0.9445 C "
    "0.1303 0.9535 0.1365 0.9625 0.1430 0.9713 C 0.1899 0.9585 0.2382 "
    "0.9512 0.2867 0.9485 C 0.2968 0.9481 0.3068 0.9478 0.3169 0.9478 C "
    "0.3372 0.9479 0.3572 0.9489 0.3774 0.9507 C 0.3937 0.9523 0.4098 "
    "0.9544 0.4260 0.9569 L 0.4380 0.9590 C 0.4589 0.9630 0.4795 0.9677 "
    "0.5000 0.9736 C 0.5205 0.9677 0.5411 0.9630 0.5620 0.9590 C 0.5781 "
    "0.9562 0.5942 0.9538 0.6104 0.9519 C 0.6266 0.9502 0.6428 0.9490 "
    "0.6590 0.9483 C 0.6711 0.9478 0.6831 0.9477 0.6951 0.9479 C 0.7134 "
    "0.9484 0.7316 0.9495 0.7499 0.9514 C 0.7860 0.9553 0.8219 0.9617 "
    "0.8570 0.9713 C 0.8635 0.9625 0.8697 0.9535 0.8758 0.9445 L 0.8891 "
    "0.9235 L 0.9014 0.9018 L 0.9128 0.8796 L 0.9234 0.8569 L 0.9330 "
    "0.8337 L 0.9416 0.8102 L 0.9475 0.7917 "
)

M1_4_SHIELD = (
    "M 0.5000 0.0015 C 0.4554 0.0549 0.3884 0.0875 0.3187 0.0875 C 0.3177 "
    "0.0875 0.3016 0.0875 0.3006 0.0875 C 0.2963 0.0875 0.2801 0.0875 "
    "0.2758 0.0875 C 0.1245 0.0875 0.0011 0.2110 0.0011 0.3623 C 0.0011 "
    "0.4558 0.0608 0.5245 0.0608 0.6212 C 0.0608 0.6870 0.0385 0.7552 "
    "0.0000 0.8073 L 0.1980 0.9976 C 0.2387 0.9632 0.2935 0.9414 0.3479 "
    "0.9414 C 0.4031 0.9414 0.4593 0.9623 0.5000 0.9985 C 0.5407 0.9623 "
    "0.5969 0.9414 0.6521 0.9414 C 0.7065 0.9414 0.7613 0.9632 0.8020 "
    "0.9976 L 1.0000 0.8073 C 0.9615 0.7552 0.9392 0.6870 0.9392 0.6212 C "
    "0.9392 0.5245 0.9989 0.4558 0.9989 0.3623 C 0.9989 0.2110 0.8755 "
    "0.0875 0.7242 0.0875 C 0.7199 0.0875 0.7037 0.0875 0.6994 0.0875 C "
    "0.6984 0.0875 0.6823 0.0875 0.6813 0.0875 C 0.6116 0.0875 0.5446 "
    "0.0549 0.5000 0.0015 Z M 0.5000 0.0015 "
)


# Numeral placement, measured off the same drawings: the Interstate number is
# centred in the blue field below the crown, the U.S. number on the shield's
# own centre. num_dy is a fraction of icon height from the icon centre.
_NUMERAL = {
    'interstate': {'num_dy': -0.05, 'num_frac': 0.45,
                   'num_color': SIGN_WHITE, 'num_outline': INTERSTATE_BLUE},
    'us': {'num_dy': 0.0, 'num_frac': 0.50,
           'num_color': SIGN_BLACK, 'num_outline': SIGN_WHITE},
}

# Icons render at this pixel size and are scaled down by OffsetImage, so the
# shape stays crisp at any on-map size. matplotlib draws an OffsetImage at
# zoom * px / 72 inches, so a caller that wants a shield N points tall asks for
# zoom_for_points(N) -- see there for why callers think in points, not zoom.
SHIELD_PX = 256

_CACHE = {}


def zoom_for_points(points, px=None):
    """OffsetImage zoom that draws the icon `points` tall.

    The old hand-drawn shields were a 150px array, so a map's size knob used to
    mean "fraction of 150px". Going through points keeps those knobs meaning the
    same thing on the map while the artwork underneath changes resolution."""
    return float(points) / float(px or SHIELD_PX)


def _svg_path(d):
    """Parse the M/L/C/Z subset pdftocairo emits into a matplotlib Path."""
    from matplotlib.path import Path
    tok = [(c, n) for c, n in re.findall(r'([MLCZ])|(-?\d+\.?\d*)', d)]
    seq = [('c', c) if c else ('n', float(n)) for c, n in tok]
    verts, codes, cmd, i = [], [], None, 0
    while i < len(seq):
        kind, val = seq[i]
        if kind == 'c':
            cmd = val
            i += 1
            if cmd == 'Z':
                verts.append((0.0, 0.0))
                codes.append(Path.CLOSEPOLY)
            continue
        if cmd == 'M':
            verts.append((seq[i][1], seq[i + 1][1]))
            codes.append(Path.MOVETO)
            i += 2
        elif cmd == 'L':
            verts.append((seq[i][1], seq[i + 1][1]))
            codes.append(Path.LINETO)
            i += 2
        elif cmd == 'C':
            for k in range(3):
                verts.append((seq[i + 2 * k][1], seq[i + 2 * k + 1][1]))
                codes.append(Path.CURVE4)
            i += 6
        else:                       # unreachable for this data; stay safe
            i += 1
    return Path(np.asarray(verts), codes)


def shield_image(kind='interstate', px=None, edge='#0A0A0A', edge_lw=4.0):
    """RGBA array of a route marker plus its numeral placement metadata.

    kind   'interstate' (M1-1) or 'us' (M1-4).
    px     rendered size in pixels; stamped through OffsetImage, so this only
           sets how much resolution is available, not the on-map size.
    edge   black keyline wrapped around the sign face. Not decoration: a
           white U.S. shield or the white border of an Interstate marker both
           vanish into a pale temperature fill without it. Scaled at the render
           size, so it thins down with the icon instead of going chunky.
           None to omit.

    Rendered once per (kind, px, edge) and cached -- these get stamped dozens
    of times per figure and hundreds of times per animation."""
    px = px or SHIELD_PX
    key = (kind, px, edge, edge_lw)
    if key in _CACHE:
        return _CACHE[key]
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch

    fig = plt.figure(figsize=(px / 100.0, px / 100.0), dpi=100)
    fig.patch.set_alpha(0)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.axis('off')
    # A hair of margin so the keyline isn't clipped by the canvas edge.
    ax.set_xlim(-0.03, 1.03)
    ax.set_ylim(-0.03, 1.03)
    ax.set_aspect('equal')

    if kind == 'interstate':
        # White sign face, then the blue field and red crown on top of it --
        # the same three shapes, in the same order, as the M1-1 drawing.
        ax.add_patch(PathPatch(_svg_path(M1_1_OUTLINE), facecolor=SIGN_WHITE,
                               edgecolor=edge or 'none',
                               linewidth=edge_lw if edge else 0.0))
        ax.add_patch(PathPatch(_svg_path(M1_1_BLUE), facecolor=INTERSTATE_BLUE,
                               edgecolor='none'))
        ax.add_patch(PathPatch(_svg_path(M1_1_RED), facecolor=INTERSTATE_RED,
                               edgecolor='none'))
    else:
        ax.add_patch(PathPatch(_svg_path(M1_4_SHIELD), facecolor=SIGN_WHITE,
                               edgecolor=edge or SIGN_BLACK,
                               linewidth=edge_lw if edge else 1.0))

    buf = io.BytesIO()
    fig.savefig(buf, format='png', transparent=True, dpi=100)
    plt.close(fig)
    buf.seek(0)
    img = plt.imread(buf)
    meta = dict(_NUMERAL[kind])
    _CACHE[key] = (img, meta)
    return img, meta


def numeral_kwargs(kind, label, height_deg):
    """Text kwargs for a route number drawn on `kind`'s shield.

    `height_deg` is the icon's drawn height in degrees, so the numeral's offset
    lands where the sign puts it at any zoom instead of via a per-map fudge.
    Returns (dy_degrees, dict-of-text-kwargs); the caller supplies fontsize,
    which it alone knows in points."""
    meta = _NUMERAL[kind]
    kw = {'color': meta['num_color'], 'fontweight': 'bold',
          'ha': 'center', 'va': 'center'}
    return meta['num_dy'] * height_deg, kw
