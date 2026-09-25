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

_HERE = _fb_sources.ROOT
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


# See fb_banner.LITE. The tamper-evident background and the ghost watermark
# are there to protect a FILE that leaves the app; a chart being read inside
# the app is not going anywhere, and the texture only costs contrast against
# the data. fb_figcapture flips this for interactive renders, and FB_LITE=1
# opts a whole process in -- the GUI's "Saved look: Minimal" subprocess saves,
# which want exactly the in-app look on disk (see fb_banner.LITE).
LITE = os.environ.get('FB_LITE', '') in ('1', 'true', 'True')


def lite():
    return bool(LITE)


def _remember(fig, *artists):
    """Keep what this module drew on `fig`, so a look swap can take it off.

    The anti-tamper furniture belongs to the LOOK, not to the picture: its
    whole job is to protect a file that leaves the app, and the minimal look
    is the chart as the app itself draws it. Every product that watermarks
    goes through here, so one register covers the family with no per-product
    wiring."""
    if fig is None:
        return
    try:
        got = getattr(fig, '_fb_tamper', None)
        if got is None:
            got = fig._fb_tamper = []
        got.extend(a for a in artists if a is not None)
    except Exception:
        pass


def set_visible(fig, on):
    """Show or hide everything this module drew on `fig`. Returns the count.

    HIDDEN, not removed. The texture is an axes carrying a gradient image and
    forty-odd micro-text artists, and the ghost is an image anchored in the
    map; rebuilding either would mean keeping the arguments nobody kept.

    Hiding does a second thing removal would not. A hidden axes is invisible
    to fb_figcapture._reclaim_header_space, and the texture axes spans the
    whole figure -- so while it was visible it WAS "the largest axes", and the
    reclaim moved it (nowhere, it already filled the frame) instead of the
    map. That is why a minimal twin of a whole-figure product came out with a
    bald band where the broadcast plate's bar had been: the band was there to
    be reclaimed and the thing that reclaims it was looking at the wrong
    axes."""
    n = 0
    for a in list(getattr(fig, '_fb_tamper', ()) or ()):
        try:
            a.set_visible(bool(on))
            n += 1
        except Exception:
            pass
    return n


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


# ---------------------------------------------------------------------------
# Dynamic (anti-tamper) background
# ---------------------------------------------------------------------------
# A flat figure/panel colour is trivially defeated: a thief eyedrops the fill
# colour in MS Paint and paints over the emblem + byline, leaving no trace. A
# smoothly-VARYING background makes any flat paint-over show up as a dead patch.
# Three layers stack for tamper-evidence that reads as premium design, not noise:
#   1. a diagonal multi-stop gradient (large fills obviously break it),
#   2. subtle per-pixel grain (a flat fill can't be eyedropped to match it —
#      this is what defeats a SMALL local patch the gradient alone would miss),
#   3. faint tiled micro-text of the brand/byline baked across the whole canvas
#      (banknote-style — removing the mark means repainting the entire surface).
# It is tamper-EVIDENT, not tamper-proof; a skilled editor could still rebuild
# it, but the casual MS-Paint theft the emblem guards against is made obvious.
_BG_CACHE = {}


def _dynamic_bg_array(h, w, grain=0.014, seed=7,
                      c0=(0x25, 0x2c, 0x3a), c1=(0x17, 0x1b, 0x26),
                      c2=(0x2c, 0x24, 0x38)):
    """Diagonal 3-stop gradient + vignette + per-pixel grain, as an (h,w,3)
    float array in [0,1]. Colours default to on-theme dark blues/plum."""
    import numpy as np
    key = (h, w, round(grain, 4), seed, c0, c1, c2)
    if key in _BG_CACHE:
        return _BG_CACHE[key]
    c0 = np.array(c0) / 255.0
    c1 = np.array(c1) / 255.0
    c2 = np.array(c2) / 255.0
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    t = np.clip((xx / max(w - 1, 1)) * 0.55 + (1.0 - yy / max(h - 1, 1)) * 0.45, 0, 1)
    a = np.clip(t * 2.0, 0, 1)[..., None]
    b = np.clip(t * 2.0 - 1.0, 0, 1)[..., None]
    img = (c0 * (1 - a) + c1 * a) * (1 - b) + c2 * b
    cy, cx = h / 2.0, w / 2.0
    r = np.sqrt(((yy - cy) / cy) ** 2 + ((xx - cx) / cx) ** 2)
    img = img * (1.0 - 0.10 * np.clip(r, 0, 1.4))[..., None]
    img = img + np.random.default_rng(seed).standard_normal((h, w, 1)) * grain
    img = np.clip(img, 0, 1)
    _BG_CACHE[key] = img
    return img


def draw_dynamic_background(fig, panels='auto', panel_alpha=0.5, grain=0.014,
                            microtext='FROSTBYTE  ·  METOC',
                            micro_alpha=0.05, px=(720, 1000), seed=7):
    """Paint the tamper-evident dynamic background onto `fig` (see notes above).

    Draws one continuous gradient+grain image behind everything, tiles faint
    brand micro-text across it, and (so the texture also protects the in-plot
    ghost watermark) makes the data panels semi-transparent to let it bleed
    through subtly.

    panels       -- axes to make semi-transparent so the texture shows through:
                    'auto' = every opaque, non-trivial axes present now; a list
                    of Axes to target them explicitly; or None to leave panels
                    fully opaque (texture only in the figure margins).
    panel_alpha  -- facecolor alpha applied to those panels (lower = more texture
                    bleed; 0.5 keeps panels predominantly dark for legibility).
    micro_alpha  -- opacity of the tiled micro-text (keep low; it must not fight
                    the data).
    Guarded: any failure is swallowed so a product never dies on chrome.
    """
    if lite():
        return None
    try:
        import numpy as np  # noqa: F401
        if getattr(fig, '_fb_dynbg_done', False):
            return None                      # already drawn on this figure
        fig._fb_dynbg_done = True
        # Match the figure facecolor to the texture's darkest (vignetted-edge)
        # tone. Under bbox_inches='tight' the pad border sits OUTSIDE this
        # full-figure texture axes and is painted with the savefig facecolor
        # (almost every product passes fig.get_facecolor()); a gray figure color
        # leaves that border as a bare gray ring the anti-tamper overlay can't
        # reach. Retoning it to the texture's dark edge makes any such ring blend
        # into the vignette suite-wide with no per-product change. Invisible
        # in-figure: the zorder=-100 texture axes covers the whole canvas.
        fig.set_facecolor('#171b26')
        bgax = fig.add_axes([0, 0, 1, 1], zorder=-100)
        bgax.set_navigate(False)
        bgax.set_facecolor('none')
        bgax.imshow(_dynamic_bg_array(px[0], px[1], grain=grain, seed=seed),
                    extent=[0, 1, 0, 1], aspect='auto', interpolation='bilinear',
                    zorder=-100)
        bgax.set_xlim(0, 1)
        bgax.set_ylim(0, 1)
        bgax.axis('off')
        # tiled brand micro-text (banknote-style) across the whole canvas
        if microtext and micro_alpha > 0:
            for j, yy in enumerate(np.linspace(0.04, 0.98, 9)):
                xs = np.linspace(0.02, 0.98, 5) + (0.09 if j % 2 else 0.0)
                for xx in xs:
                    bgax.text(xx, yy, microtext, transform=bgax.transAxes,
                              ha='center', va='center', rotation=28,
                              fontsize=11, fontweight='bold', color='white',
                              alpha=micro_alpha, zorder=-99, clip_on=True)
        # let the texture bleed through the data panels too
        _remember(fig, bgax)
        if panels is not None:
            if panels == 'auto':
                panels = [a for a in fig.axes
                          if a is not bgax and a.get_visible()
                          and a.patch.get_alpha() in (None, 1.0)]
            for a in panels:
                try:
                    a.set_zorder(max(a.get_zorder(), 0.1))
                    a.patch.set_alpha(panel_alpha)
                except Exception:
                    pass
        return bgax
    except Exception:
        return None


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
        # Universal anti-tamper background: every product watermarks right
        # before saving, so hooking here paints the dynamic background (margins-
        # only, once per figure) across the whole suite with no per-product
        # wiring. Products wanting panel texturing call draw_dynamic_background
        # themselves BEFORE watermarking (the once-per-figure guard makes this a
        # no-op). Drawn before the emblem resolve so it still appears if the
        # emblem art is missing.
        _fig = ax.figure
        if _fig is not None:
            try:
                draw_dynamic_background(_fig, panels=None)
            except Exception:
                pass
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
        _remember(getattr(ax, 'figure', None), box)
        return box
    except Exception:
        return None


def draw_fig_watermark(fig, **kw):
    """Watermark a figure's dominant content axes (largest drawn area) — for
    save hooks that only receive the figure. On single-map products that is
    the map itself; skip axes that are pure chrome (invisible/zero-area)."""
    if lite():
        return None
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
