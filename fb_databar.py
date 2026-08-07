"""FrostByte data bar — the black strip along the foot of a satellite or radar
image that says what you are looking at and when.

ON THE IMAGE, not under the product. It goes inside the map frame, over the
imagery, above the colorbar — because the picture is the part that travels. Crop
the plate down to the map, screenshot it, paste it into a chat, and the strip
comes with it; a caption sitting under the colorbar would not.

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

IT IS NOT THE HEADER AGAIN. The banner across the top is branding — emblem,
byline, a title set large enough to read from across a room. This is the
caption: small, flat, and complete. They carry the same two strings on purpose,
because the header is the part a crop takes off.

Opt out with FB_DATABAR=0.
"""

import os as _os

from matplotlib.patches import Rectangle

from fb_banner import BANNER_ACCENT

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


def bar_text(ident, valid):
    """The one line the bar carries: what it is, then when it is good for,
    upper-cased and pipe-separated the way COD's reads. Either half may be
    empty."""
    parts = [p for p in ((ident or "").strip(), (valid or "").strip()) if p]
    return _caps(_SEP.join(parts))


def _fit(fig, text, span_frac, start_pt, floor_pt=3.5):
    """Shrink `text` until it fits inside `span_frac` of the FIGURE's width.
    Matplotlib can only measure a laid-out artist, so this draws first; a figure
    that cannot be drawn yet keeps the starting size rather than raising."""
    try:
        fig.canvas.draw()
        rend = fig.canvas.get_renderer()
        inv = fig.transFigure.inverted()
        pt = start_pt
        for _ in range(40):
            bb = text.get_window_extent(rend)
            x0 = inv.transform((bb.x0, bb.y0))[0]
            x1 = inv.transform((bb.x1, bb.y0))[0]
            if (x1 - x0) <= span_frac or pt <= floor_pt:
                return pt
            pt -= 0.5
            text.set_fontsize(pt)
        return pt
    except Exception:
        return start_pt


def draw_on_axes(ax, ident, valid, *, h_in=None, accent=BANNER_ACCENT,
                 face="#000000"):
    """Lay the data bar along the bottom edge of `ax` -- ON the imagery, inside
    the map frame, which is where COD's sits and what makes it survive a crop
    down to the picture.

    NOT under the finished product. Below the colorbar it would be a caption for
    the whole plate; at the foot of the map it is part of the image, and an
    image lifted out of the plate takes it along.

    ident -- what this is: bird, sector, channel.
    valid -- when it is good for.

    The two are joined into ONE line and centred, which is how COD's reads and
    what keeps the strip legible when the map is narrow: split left and right, a
    long identity and a long stamp meet in the middle and there is nowhere for
    either to go. Centred, the line just sets smaller.

    Returns the bar's height as a fraction of the axes, or 0.0 when the bar is
    switched off or there is nothing to put in it."""
    if not enabled():
        return 0.0
    line = bar_text(ident, valid)
    if not line:
        return 0.0

    fig = ax.figure
    fw, fh = fig.get_size_inches()
    if h_in is None:
        h_in = default_h_in(fig)
    # Axes fractions, so the strip keeps its INCHES whatever shape cartopy
    # settles the map into.
    pos = ax.get_position()
    ax_h_in = max(pos.height * fh, 1e-6)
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
    return h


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
