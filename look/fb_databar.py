"""FrostByte data bar — the black strip along the foot of a satellite or radar
image that says what you are looking at and when.

ON THE IMAGE, not under the product. It goes inside the map frame, at the foot
of the map, above the colorbar — because the picture is the part that travels.
Crop the plate down to the map, screenshot it, paste it into a chat, and the
strip comes with it; a caption sitting under the colorbar would not.

INSIDE the frame, but not ON TOP of the picture: on a map axes the strip pushes
the map's bottom edge down by its own height first and lands in the band that
opens up (see _reserve_band). A black bar laid over a full disk cuts the
southern limb off mid-arc, and a picture with its edge missing is a different
picture.

The College of DuPage NEXLAB convention, measured off one of their CONUS band-13
frames: a flat black band across the foot of the image — 12 px on a 1600x900, so
a bit over 1% of the height — carrying ONE centred line of monospace capitals,
what it is and when it is good for, split by a pipe, and nothing else in it. It
reads at a glance on a screenshot that has been pasted into a chat with the
header cropped off, which is what the whole thing is for: an image out of
FrostByte should never be a mystery about which bird, which channel, or which
minute.

BLACK BAR, CYAN TYPE. COD sets theirs in white; this one takes the house accent
(fb_banner.BANNER_ACCENT, the same deep-sky blue the banner's title bar and
every colorbar label carry) so the bar reads as part of FrostByte rather than as
a borrowed strip. Pure black behind it, not the figure's near-black slate: the
bar has to be a hard edge under the imagery, and #0B0E14 against a night ocean
is no edge at all.

THE CREDIT RIDES AT THE END OF THE LINE. Evan, 2026-09-22: every picture that
leaves FrostByte carries "Chart by Evan J. Lane  ·  FROSTBYTE" (fb_banner.
LITE_BRAND), and the bare imagery -- the simple-style satellite and radar
frames, the sector map's saves, the radar page's loops -- has no header to put
it in, so it goes here, in the strip's own cyan ("make the text cyan blue").
Same line, after the caption and the same pipe, so it is still ONE centred
line that sets smaller as a whole. Kept in its own casing: it is a signature,
not a designator. `credit=False` for a strip drawn under a header that already
carries it (sat.frost_databar).

IT IS NOT THE HEADER AGAIN. The banner across the top is branding — emblem,
byline, a title set large enough to read from across a room. This is the
caption: small, flat, and complete. They carry the same two strings on purpose,
because the header is the part a crop takes off.

Opt out with FB_DATABAR=0.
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

import os as _os

from matplotlib.patches import Rectangle

from fb_banner import BANNER_ACCENT, LITE_BRAND

# The bar's height as a fraction of the figure's WIDTH -- keyed off width for
# the same reason fb_banner.H_PER_WIDTH is, so a 30-inch canvas gets the same
# apparent strip as an 18-inch one instead of a ribbon half the size. 0.40 in on
# the map family's 18-inch figure: about 2% of a finished product's height,
# which is where COD's sits.
H_PER_WIDTH = 0.40 / 18.0
MIN_H_IN = 0.22

# Type as a fraction of the bar's own height, so everything inside scales with
# the strip.
_TEXT_H = 0.46
_PAD_X_IN = 0.14        # inset from the bar's ends, the fit's only hard limit
_RULE_LW = 1.2          # the cyan hairline along the bar's top edge
_SEP = "  |  "          # what joins the identity to the valid time
CREDIT = LITE_BRAND     # the house credit, last on the line (see above)
# Over the imagery, the geography and the radar blend; under the sector/legend
# furniture the map draws at 50+. The strip is part of the picture, not a label
# floating above the whole plate.
_Z = 40

# COD sets theirs in a monospace face, all caps, centred -- and monospace is the
# right call on its own merits here: the strip is mostly designators and digits
# (GOES-19, BAND 13, 01:31:17), and a fixed advance keeps a timestamp from
# jittering under itself as the minutes tick over in an animation. DejaVu Sans
# Mono by name with the generic behind it: matplotlib BUNDLES DejaVu, so the
# named face is always there rather than silently falling back to whatever the
# host calls monospace.
FONT_FAMILY = ["DejaVu Sans Mono", "monospace"]


def enabled():
    """Is the data bar switched on? (FB_DATABAR=0 opts out.)"""
    return str(_os.environ.get("FB_DATABAR", "1")).strip().lower() not in (
        "0", "false", "no", "off")


def _reserve_band(ax, h_in, ax_h_in):
    """Make room for the strip at the foot of the map instead of laying it over
    the picture.

    The bar is opaque, so wherever it lands it hides what is under it -- and on
    a full-disk frame what is under it is the southern limb, chopped off
    mid-arc. COD's bar covers imagery too, but their frames are rectangular
    sectors where the bottom rows are more of the same scene; a disk has an EDGE
    down there, and an edge you cannot see is a different picture.

    So the map's y-range grows DOWNWARD by the strip's height before the strip
    is drawn, and the band that opens up comes back EMPTY -- cartopy fixes the
    axes' boundary path when the extent is set, and a later change to the limits
    does not move it, so nothing is drawn past the edge of the view. Black space
    under the limb on a disk, plain canvas under the frame on a sector; either
    way the bar covers no picture.

    MAP AXES ONLY, and that is the same fact from the other side: on an ordinary
    axes there is no boundary to clip against, so a taller y-range is not a
    margin but a longer AXIS -- it would hang the meso cross-sections' pressure
    scale below the surface to make room for a caption. Those keep the strip
    over the plot, as before.

    The AXES BOX is left alone -- only the data range moves -- so the strip
    stays inside the map frame and every layout the products compute off
    ax.get_position() still holds. Cartopy's fixed aspect narrows the settled
    box by the same fraction (~4% on the sat family), which is why callers must
    re-read the position after the header rather than before.

    Once per axes: an animation that reuses its figure would otherwise walk the
    bottom edge down a band per frame."""
    if getattr(ax, "_fb_databar_band", None) is not None:
        return
    # Duck-typed rather than an isinstance against cartopy: this module is meant
    # to import nothing heavier than a matplotlib patch, and a GeoAxes is the
    # only axes carrying both a projection and a map extent.
    if not (hasattr(ax, "projection") and hasattr(ax, "get_extent")):
        return
    # A locked aspect is what makes the extra range a MARGIN: the box shrinks to
    # match and the picture keeps its shape. Let go of it (nothing in the family
    # does, but a map axes is free to) and the same call would stretch the scene
    # 4% flatter to fill the box it kept -- distorted imagery for a caption.
    if ax.get_aspect() == "auto":
        return
    r = h_in / max(ax_h_in, 1e-6)
    if not 0.0 < r < 0.5:
        return
    lo, hi = ax.get_ylim()
    span = hi - lo                      # signed: negative on an inverted axes
    ax.set_ylim(lo - span * r / (1.0 - r), hi)
    ax._fb_databar_band = h_in


def default_h_in(fig):
    """This figure's natural data-bar height in inches."""
    return max(MIN_H_IN, H_PER_WIDTH * fig.get_size_inches()[0])


# Units that must survive the upper-casing intact. str.upper() maps the MICRO
# SIGN to a Greek capital Mu, which sets as a plain M -- so "10.3µm" came out of
# the caps pass reading "10.3 MM", micrometres relabelled as millimetres on the
# face of a product, and every IR and WV channel on the menu carries one. Held
# as the whole UNIT rather than just the sign: "µM" would keep the prefix but is
# micromolar, and a wavelength is not a concentration.
_KEEP_TOKENS = ("µm", "μm")      # micro sign + m, Greek small mu + m


def _caps(s):
    """Upper-case, leaving _KEEP_TOKENS alone."""
    out, i = [], 0
    while i < len(s):
        for tok in _KEEP_TOKENS:
            if s.startswith(tok, i):
                out.append(tok)
                i += len(tok)
                break
        else:
            out.append(s[i].upper())
            i += 1
    return "".join(out)


def bar_text(ident, valid, res=None):
    """The one line the bar carries: what it is, then when it is good for,
    upper-cased and pipe-separated the way COD's reads. Either half may be
    empty.

    `res` is the sampling of the picture ("2.0 km"), and it rides the IDENTITY
    half, which is where COD sets theirs -- their band-13 frames read
    '... ("CLEAN" LONGWAVE INFRARED WINDOW) 2.0 KM | VALID ...'. It belongs
    with what the picture IS rather than with when: two frames of the same
    channel at the same minute can be different pictures if one was blended
    onto a coarser grid, and on a composite that is exactly what varies."""
    ident = (ident or "").strip()
    res = (res or "").strip()
    if ident and res:
        ident = f"{ident}  \u00b7  {res}"
    elif res:
        ident = res
    parts = [p for p in (ident, (valid or "").strip()) if p]
    return _caps(_SEP.join(parts))


def strip_line(ident, valid, res=None, credit=True):
    """What the strip actually SETS: bar_text's caption, then the house
    credit after the same pipe -- unless `credit` is off or there is no
    caption (a strip with nothing to say is not drawn at all, credit or no).
    bar_text stays the caption alone: sector_map keeps a copy of that rule
    and test_sat_preview pins the two against each other."""
    line = bar_text(ident, valid, res)
    if line and credit:
        line = f"{line}{_SEP}{CREDIT}"
    return line


# The dpi the family SAVES at: 200 for the satellite plates and the plain
# pictures, 140 for the radar, world-radar and meso products. Both are measured
# and the WIDEST wins, so one strip fits whichever of them writes it -- see
# _text_frac for why a fit at one dpi does not hold at another.
FIT_DPIS = (140, 200)


def _text_frac(fig, text, dpi):
    """`text`'s width as a fraction of the figure, AS IT WILL RENDER AT `dpi`.

    Not the same number at every dpi, which is the whole reason this exists.
    Glyph advances are hinted to whole pixels at the resolution being drawn, so
    a line measured on the 100-dpi canvas and then written by savefig(dpi=200)
    comes out a different width -- measured at 8% wider on the 182-character
    North America composite line, which is enough to run a fitted strip off both
    ends of the picture. It does not even move in one direction: the same line
    measured 0.728 of the figure at 100 dpi, 0.809 at 150 and 0.789 at 200.

    So the fit asks a renderer at the SAVE dpi instead of the canvas one. The
    renderer is a throwaway 10x10 -- its buffer bounds nothing about text
    metrics, only the canvas it would draw into, and full-size ones measure to
    the same fraction."""
    from matplotlib.backends.backend_agg import RendererAgg
    fw = fig.get_size_inches()[0]
    bb = text.get_window_extent(RendererAgg(10, 10, dpi))
    return (bb.x1 - bb.x0) / max(fw * dpi, 1e-9)


def _widest(fig, text):
    """The widest this line renders at any dpi the family saves at (plus the
    figure's own, for anything looking at the canvas)."""
    dpis = set(FIT_DPIS) | {int(round(fig.dpi))}
    return max(_text_frac(fig, text, d) for d in dpis)


def _fit(fig, text, span_frac, start_pt, floor_pt=3.5):
    """Shrink `text` until it fits inside `span_frac` of the FIGURE's width --
    at the resolution the file will be WRITTEN at, not the one the canvas
    happens to be carrying (see _text_frac).

    Falls back to the canvas renderer if the Agg one cannot be built (a
    non-Agg backend), which needs a laid-out artist and so draws first; a
    figure that cannot be drawn yet keeps the starting size rather than
    raising."""
    try:
        try:
            measure = lambda: _widest(fig, text)
            measure()                       # probe: raises here, not mid-loop
        except Exception:
            fig.canvas.draw()
            rend = fig.canvas.get_renderer()
            inv = fig.transFigure.inverted()

            def measure():
                bb = text.get_window_extent(rend)
                return (inv.transform((bb.x1, bb.y0))[0]
                        - inv.transform((bb.x0, bb.y0))[0])
        pt = start_pt
        for _ in range(40):
            if measure() <= span_frac or pt <= floor_pt:
                return pt
            pt -= 0.5
            text.set_fontsize(pt)
        return pt
    except Exception:
        return start_pt


def draw_on_axes(ax, ident, valid, *, res=None, h_in=None, accent=BANNER_ACCENT,
                 face="#000000", credit=True):
    """Lay the data bar along the bottom edge of `ax` -- inside the map frame,
    which is where COD's sits and what makes it survive a crop down to the
    picture. On a map axes it takes its band out of the view rather than out of
    the imagery (see _reserve_band).

    NOT under the finished product. Below the colorbar it would be a caption for
    the whole plate; at the foot of the map it is part of the image, and an
    image lifted out of the plate takes it along.

    ident -- what this is: bird, sector, channel.
    valid -- when it is good for.
    res   -- how finely it is sampled ("2.0 km"); joins the identity half.
    credit -- end the line with the house credit (see the module docstring);
              off only where a header over the picture already carries it.

    The two are joined into ONE line and centred, which is how COD's reads and
    what keeps the strip legible when the map is narrow: split left and right, a
    long identity and a long stamp meet in the middle and there is nowhere for
    either to go. Centred, the line just sets smaller.

    Returns the bar's height as a fraction of the axes, or 0.0 when the bar is
    switched off or there is nothing to put in it."""
    if not enabled():
        return 0.0
    line = strip_line(ident, valid, res, credit=credit)
    if not line:
        return 0.0

    fig = ax.figure
    fw, fh = fig.get_size_inches()
    if h_in is None:
        h_in = default_h_in(fig)
    # Whatever was already in that corner, noted BEFORE the strip adds anything
    # of its own -- _lift_texts moves what the bar would bury, and must not be
    # handed the bar's own line to shuffle around (see below).
    _prior_texts = list(ax.texts)
    # Axes fractions, so the strip keeps its INCHES whatever shape cartopy
    # settles the map into.
    pos = ax.get_position()
    ax_h_in = max(pos.height * fh, 1e-6)

    # Push the map's bottom edge down by the strip's height, then let cartopy
    # settle the box again -- the strip lands on the band that opens up rather
    # than on the picture. The box's HEIGHT survives (a fixed aspect trades
    # width, not height), so the fraction below is the same either way.
    _reserve_band(ax, h_in, ax_h_in)
    try:
        fig.canvas.draw()
        pos = ax.get_position()
        ax_h_in = max(pos.height * fh, 1e-6)
    except Exception:
        pass                # unsettled layout -- the strip still draws

    ax_w_in = max(pos.width * fw, 1e-6)
    h = min(0.5, h_in / ax_h_in)
    pad = _PAD_X_IN / ax_w_in

    ax.add_patch(Rectangle(
        (0.0, 0.0), 1.0, h, transform=ax.transAxes, facecolor=face,
        edgecolor="none", zorder=_Z, clip_on=False))
    # A hairline along the top edge, drawn as its own thin rectangle rather than
    # as the bar's edgecolor -- an edge would run down the sides and across the
    # bottom too, boxing the strip in when all it needs is a lid. Over a
    # night-ocean scene the black bar and the imagery meet with nothing between
    # them, and the bar reads as the image running out rather than as a caption.
    rule_h = max(_RULE_LW / 72.0, 0.02 * h_in) / ax_h_in
    ax.add_patch(Rectangle(
        (0.0, h - rule_h), 1.0, rule_h, transform=ax.transAxes,
        facecolor=accent, edgecolor="none", zorder=_Z + 0.1, clip_on=False))

    # Points from the bar's own height: 72 pt per inch, times the share of the
    # strip the type is meant to occupy.
    pt = max(4.0, _TEXT_H * h_in * 72.0)
    t = ax.text(0.5, h / 2.0, line, color=accent, fontsize=pt,
                family=FONT_FAMILY, ha="center", va="center",
                zorder=_Z + 0.2, transform=ax.transAxes, clip_on=False)
    _fit(fig, t, (1.0 - 2 * pad) * pos.width, pt)
    _lift_legends(ax, h)
    _lift_texts(ax, h, _prior_texts)
    return h


def _lift_texts(ax, h, texts):
    """Move the corner stamps the strip would bury up clear of it.

    Same job as _lift_legends, for plain text: meso_wpac sets its headline
    number 1.4% up the axes, in the lower-left corner, and the band runs to
    about 5% -- so the strip has been sitting on top of it. A number that is
    half there is worse than none, because it still reads as a number.

    THE WHOLE CORNER MOVES, not just the buried rows. Corner text comes in
    stacks -- sat.py writes three GLM strike-time rows this way, 3% apart, where
    the order IS the reading (earliest at the top, latest at the foot) -- so
    lifting only the rows that fell under the bar would shuffle the middle one
    above the first and leave unrelated timestamps. Everything anchored in the
    bottom half of the axes goes up by the same band, which clears the strip and
    leaves the stack exactly as its author stacked it.

    AXES-FRACTION TEXT ONLY. A label placed in data coordinates -- every city
    name, every storm tag -- is pinned to a place on the ground, and sliding it
    up the frame would move it off the town it names. Those are left alone; the
    strip covers the map's bottom edge and whatever ground is down there, which
    is the trade the band already made.

    `texts` is the axes' text as it stood BEFORE the bar drew: the bar's own
    line lives in the same band, and lifting it would carry it off its strip."""
    try:
        low = [t for t in texts
               if t.get_transform() is ax.transAxes and t.get_position()[1] < 0.5]
        if not any(t.get_position()[1] < h for t in low):
            return                      # nothing of theirs is under the strip
        for t in low:
            x, y = t.get_position()
            t.set_position((x, y + h))
    except Exception:
        pass            # cosmetic -- never lose a render over a corner stamp


def _lift_legends(ax, h):
    """Move any legend the strip would sit on top of up clear of it.

    The radar frames put their hazard key at the map's LOWER LEFT, which is
    exactly the band the bar now occupies -- and because the line is centred,
    a tall key eats the start of it. The bar makes room for itself rather than
    the legends each learning about it: this runs at the one place that knows
    both the strip's height and what is already on the axes.

    Re-anchoring, not moving: the legend keeps whatever `loc` it was built with,
    inside an axes box shortened by the bar."""
    try:
        from matplotlib.legend import Legend
        fig = ax.figure
        legs = [a for a in ax.get_children() if isinstance(a, Legend)]
        if not legs:
            return
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        for leg in legs:
            bb = leg.get_window_extent(rend).transformed(ax.transAxes.inverted())
            if bb.y0 < h:
                leg.set_bbox_to_anchor((0.0, h, 1.0, 1.0 - h),
                                       transform=ax.transAxes)
    except Exception:
        pass            # cosmetic -- never lose a render over legend placement
