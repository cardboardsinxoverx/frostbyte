"""The pane look: a chart drawn to be READ INSIDE the Charts page.

Evan, 2026-09-19, at the Charts page: "the image quality of viewing the
analysis and forecast maps on here is low quality. its hard to read the town
names. it could all around look better ... i dont know if you could take the
finished products resolution and cram it into this smaller space in the GUI
and expect good quality, that's probably why this is looking the way it is."
And, a little later: "i want to keep the big size for the rendered or saved
product though."

He was right about why. A product is a poster: 18 inches across at 200 dpi,
3600 px, with ten-point town names that are 28 px tall on it. The page's pane
is wide and SHORT (about 1600 x 630 on his screen), a frame is fit by height,
and a third of a frame is matte and furniture -- so the map landed 842 px wide,
a 3.7x reduction, and a town name came out under 8 px tall. It got there by
way of a 1600 px JPEG with its color halved, shrunk a second time by the
canvas. No amount of care in the shrinking makes 8 px type readable.

So the page's frames are drawn for the pane instead (FB_PANE=1, set by the
Charts page's lanes and by nothing else):

  THE SAME PLATE ON FEWER INCHES. Every figure is laid out at SCALE of its
  product size while type, line weights, barbs and stamps keep their POINTS,
  so all of it is 1/SCALE larger against the map -- by the engine's own layout
  code, run at the true size, so a label still clears its neighbors and a key
  still fits its band. (Resizing a finished figure does neither.)

  NO DEAD MATTE. The margins and the empty bands between the furniture are
  trimmed after the save (weather_maps._pane_trim): in a pane bound by its
  height every dead row is map that was not drawn.

  HALF THE BARBS, staggered (weather_maps.barb_style): the same ink per
  square inch the big plate carries.

  PX ACROSS, about twice the pane: supersampled where the pane is small and
  one-to-one on a large monitor.

THE PRODUCT IS UNTOUCHED. Nothing here runs unless FB_PANE is set, so a
Generate, a saved chart and every file in the output tree are the 3600 px
product they always were. The page's Save renders the hour again at full
size for exactly that reason (frostbyte_gui._save_full).

Stdlib only: fb_banner imports this, and fb_banner weighs nothing.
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

ON = os.environ.get('FB_PANE', '') in ('1', 'true', 'True')

SCALE = 0.70        # plate inches, against the 18 x 11 product
PX = 2200           # pixels across the plate before the trim
PRODUCT_IN = 18.0   # the product plate's width, which PX is reckoned against
LOOK = 'pane'       # what a frame's sidecar says it is (see is_pane)


def plate(width_in, height_in):
    """A figure size in inches, as this look draws it."""
    if not ON:
        return (width_in, height_in)
    return (width_in * SCALE, height_in * SCALE)


def dpi(product_dpi):
    """The save resolution: PX across an 18-inch product's worth of plate."""
    if not ON:
        return product_dpi
    return max(72, int(round(PX / (PRODUCT_IN * SCALE))))


def type_boost():
    """How much larger a size that is reckoned from the FIGURE'S WIDTH has to
    be to keep pace with the type that is set in points (the lite header is
    the one: fb_banner sizes it to the figure)."""
    return (1.0 / SCALE) if ON else 1.0
