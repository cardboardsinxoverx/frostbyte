"""FrostByte broadcast banner — the state maps' TV-style header, shared.

The state maps (ga_wx_old.py and its ports) draw a two-tier broadcast banner:
a glossy cyan title bar over a black gloss sub-bar, with a square emblem bezel
butted against the banner's left edge and a small gel chip at the far right.
This module is that header, generalized so the CONUS/OCONUS map family
(weather_maps.draw_glass_map_header) and the Skew-T (skewt.draw_glass_header)
can share ONE implementation instead of each growing a copy.

Two things had to generalize. The state maps pin the banner to a fixed 16x16
figure; here it anchors to whatever left/right edges the caller passes (a map's
drawn frame, a Skew-T's bar span) and sizes itself in INCHES so it reads the
same on any figure aspect. And the right-hand chip carries an OFFICIAL time
(SPC/WPC issuance, a model run, a sounding's launch cycle) supplied by the
caller as `stamp` — not the wall-clock time the image was made, which the
sub-bar already shows. No stamp -> no chip.

Opt in with FB_BANNER_THEME=1; every product that routes through the two
headers above switches together.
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

import logging
import os as _os
import fb_pane as _fb_pane
import re

import numpy as np
import matplotlib.colors as mcolors
import matplotlib.patheffects as pe
import matplotlib.lines as _mlines
from matplotlib.patches import FancyBboxPatch
import matplotlib.patches as _mpatches

# House accent: FrostByte's GLASS_ACCENT deep-sky blue, NOT the state maps'
# #00AEEF. The two render differently on purpose — #00AEEF hits the hand-tuned
# preset below, whose gradient opens on a pale white-cyan highlight, while
# #00BFFF takes the HSV ramp and stays saturated blue to the top edge. Evan
# picked the bluer one off the Skew-T (which had been passing its own accent all
# along) and asked for it everywhere.
BANNER_ACCENT = '#00BFFF'
STATE_MAP_ACCENT = '#00AEEF'   # the state maps' HEADER_ACCENT, still honored below

# Bottom edge (figure fraction) of the most recently drawn banner. The banner
# runs the full width of the figure, so a product's side-crop has to measure its
# content BELOW this line — otherwise the banner alone would hold every column
# "occupied" and a sector map would stop cropping to its frame.
LAST_BOTTOM = None

# The banner's height as a fraction of the figure's WIDTH. 1.52 in on the map
# family's 18-inch figure is the reference look; keying off width (rather than a
# fixed inch value) is what makes the 30-inch Skew-T canvas render the same
# banner instead of one half the apparent size. Every dimension inside the
# banner — type sizes, paddings, the bezel's inset — is then derived from the
# banner's own height, so the whole header scales as one piece.
H_PER_WIDTH = 1.52 / 18.0


def default_h_in(fig):
    """This figure's natural banner height in inches."""
    return H_PER_WIDTH * fig.get_size_inches()[0]


_EMBLEM = []          # one-slot cache; [] = not tried yet, [None] = unavailable


def load_emblem():
    """The FrostByte emblem for the bezel, loaded independently of any product
    module. Every family already has its own rasterizer, but the specialty plots
    shouldn't have to import a 14k-line map module just to fill the corner:
    prefer the PNG shipped beside the SVG, fall back to cairosvg, else None (the
    bezel then draws its text fallback)."""
    if _EMBLEM:
        return _EMBLEM[0]
    arr = None
    try:
        import fb_paths
        svg = _os.path.join(fb_paths.BASE_DIR, 'icons', 'new icons',
                            'frostbyte_metoc_icon.svg')
        png = _os.path.splitext(svg)[0] + '.png'
        from PIL import Image
        if _os.path.exists(png):
            arr = np.asarray(Image.open(png).convert('RGBA'))
        else:
            import io
            import cairosvg
            arr = np.asarray(Image.open(io.BytesIO(cairosvg.svg2png(
                url=svg, output_width=512, output_height=512))).convert('RGBA'))
        if arr is not None and np.issubdtype(arr.dtype, np.integer):
            arr = arr.astype(np.float32) / 255.0
    except Exception:
        arr = None
    _EMBLEM.append(arr)
    return arr


# Lite mode: draw the slim one-row header instead of the broadcast plate.
# Distinct from FB_BANNER_THEME=0, which selects the older flat gel bar --
# this draws (almost) nothing.
#
# It exists for the in-app interactive charts. A saved PNG is a deliverable and
# usually wants its plate, emblem, stamp and byline; the same chart inside the
# Mesoanalysis tab is something you are reading on screen for ten seconds, and
# the title is already on the status line right above it. There the furniture is
# an inch of the window spent restating what the app has already told you.
# fb_figcapture turns this on for the duration of an interactive render.
#
# FB_LITE=1 opts a WHOLE PROCESS in, which is how a subprocess save gets the
# same minimal look the in-app charts have: the GUI's "Saved look" dropdown
# (Mesoanalysis tab) sets it on the child env when Minimal is selected, and
# never otherwise -- the broadcast plate stays the default for saved files.
LITE = _os.environ.get('FB_LITE', '') in ('1', 'true', 'True')


def lite():
    return bool(LITE)


# A forecast hour written into a chart TITLE: "CONUS Surface F108 Forecast",
# "GFS 500mb F006 Forecast", "HAFS-A - Nari - 10 m wind (F048)". Always three
# digits -- every producer formats it :03d -- which keeps this off anything
# else a title might say.
_TITLE_HOUR = re.compile(r'\s*\(F\d{3}\)|\s*\bF\d{3}\b')


def strip_forecast_hour(title):
    """The title minus its forecast hour, for a header whose blue row says it.

    The minimal header puts the hour in the accent row (FHxxx, see
    weather_maps.draw_glass_map_header), and Evan, 2026-09-19: "i decided to
    put the forecast hour in the blue text part, can you remove it from the
    white text part of the title". Said once is enough, and the title is the
    half that shrinks and ellipsizes when the row is full -- so the title is
    the half that gives the characters up.

    ONLY for the minimal look. The broadcast plate has no blue row and no
    other place that carries the hour, so its title keeps it.
    """
    return re.sub(r'\s{2,}', ' ', _TITLE_HOUR.sub('', title or '')).strip()


# Figure-fraction the slim header occupies. fb_figcapture._reclaim_header_space
# leaves this much when it grows the map upward, so the two agree about where
# the top of the map is instead of the title landing on the data.
LITE_BAND = 0.055

# Background kept under the foot of a whole-figure product in the minimal look
# (see _draw_top_lite's crop anchor). Figure fraction, sized to read like the
# clear air the header leaves above the title, so the chart sits IN a frame
# rather than running off the bottom of one.
LITE_FOOT = 0.018


# The header is MEASURED at the canvas's 100 dpi and SAVED at the plate's
# (~175 in the pane look, 200 for a product), and small type sets a few
# percent wider at the higher resolution: a 6.8 pt source list measured 911 px
# wide printed at 950, ate the whole gap, and ran into the title
# (2026-09-28). The fit plans for the wider of the two.
TEXT_SLACK = 1.06


def _wrap_title_rows(fig, t_title, t_right, x0, x1, top, rule_y,
                     keep=0.85, gap_frac=0.02, title_share=0.34):
    """Break the minimal row's title onto two rows when one row would have to
    shrink below `keep` of its size to fit beside the stamp. Breaks after a
    " — " or ": " when there is one near the middle (the product and its
    region read as two phrases), else at the word that best balances the
    rows. Leaves the title alone when one row fits, when there is nothing to
    break, or when there is no renderer to measure with; _fit_header_row
    still shrinks or trims whatever is left over."""
    try:
        r = fig.canvas.get_renderer()
        inv = fig.transFigure.inverted()

        def _w(t):
            bb = t.get_window_extent(renderer=r)
            return abs(inv.transform((bb.x1, 0))[0]
                       - inv.transform((bb.x0, 0))[0])

        text = t_title.get_text()
        words = text.split(" ")
        if len(words) < 2:
            return
        span = float(x1) - float(x0)
        # The stamp as _fit_header_row will LEAVE it: capped so the title keeps
        # `title_share` of the row. Measured at its full size, a long source
        # list left no room at all, the break was never tried, and the title
        # went straight to an ellipsis ("Southe…", 2026-09-28).
        right_w = 0.0
        if t_right is not None:
            right_w = min(_w(t_right) * TEXT_SLACK,
                          (1.0 - title_share - gap_frac) * span)
        avail = span * (1 - gap_frac) - right_w
        if avail <= 0 or _w(t_title) * TEXT_SLACK <= avail / keep:
            return
        fs = t_title.get_fontsize()
        probe = fig.text(0, -1, "", fontsize=fs, fontweight='bold')
        try:
            best = None
            for i in range(1, len(words)):
                a, b = " ".join(words[:i]), " ".join(words[i:])
                probe.set_text(a)
                wa = _w(probe)
                probe.set_text(b)
                wb = _w(probe)
                score = max(wa, wb)
                if a.endswith(("\u2014", ":", " -")) or b.startswith("\u2014"):
                    score *= 0.85          # a phrase break reads better
                if best is None or score < best[0]:
                    best = (score, a, b)
        finally:
            probe.remove()
        _score, a, b = best
        if b.startswith("\u2014 "):
            a, b = a + " \u2014", b[2:]
        # Two rows fill the band from the top to just above the rule.
        fh_pt = (float(fig.get_figheight()) or 1.0) * 72.0
        room_pt = (min(float(top), 1.0) - rule_y) * fh_pt - 3.0
        t_title.set_fontsize(min(fs, max(6.0, room_pt / 2.4)))
        t_title.set_linespacing(1.1)
        t_title.set_text(a + "\n" + b)
        t_title.set_y((min(float(top), 1.0) + rule_y) / 2.0)
    except Exception:
        return


def _fit_header_row(fig, t_title, t_right, x0, x1, gap_frac=0.02, floor=7.0,
                    right_floor=6.5, title_share=0.34):
    """Keep the title clear of the run stamp on the same row.

    The two were placed left-aligned at x0 and right-aligned at x1 with nothing
    measuring either, so a long title simply ran underneath the stamp -- e.g.
    "United States Overview Surface Analysis - MSLP, Temperature & Winds
    (GFS/ICON Blend)" printed straight through "RAP RUN 07Z - ICON RUN 06Z -
    NDBC BUOY - METAR". The longer the product name and the more sources the
    chart earned, the worse it got: the charts doing the most work were the
    ones that came out unreadable.

    Shrinks the TITLE first -- the stamp is short, factual and already smaller,
    and shrinking a run time is how you get a run time nobody can read. Below
    the floor it ellipsizes instead, because past a point a smaller font stops
    being legible and the honest move is to admit the row is full.

    But the stamp is not allowed to take the WHOLE row either. It grew when the
    valid time started carrying the weekday, the year and the local clock as
    well as the Z time (see fb_valid_time), and on a narrow figure -- an inset
    map, a squarer regional box -- that string plus a six-source run stamp can
    be wider than the span on its own. That used to leave nothing to fit the
    title into, and the function gave up and let the two print through each
    other. So the stamp yields down to `right_floor` until the title has
    `title_share` of the row to live in, and only then does the title shrink.

    Silent no-op if the backend has no renderer to measure with (the header
    then behaves exactly as it did before this existed)."""
    try:
        r = fig.canvas.get_renderer()
    except Exception:
        return
    inv = fig.transFigure.inverted()

    def _w(t):
        bb = t.get_window_extent(renderer=r)
        return abs(inv.transform((bb.x1, 0))[0] - inv.transform((bb.x0, 0))[0])

    try:
        span = float(x1) - float(x0)
        # Cap the stamp first, so `avail` below is a real number of inches the
        # title can be fitted into rather than a negative one.
        if t_right is not None:
            cap = (1.0 - title_share - gap_frac) * span
            for _ in range(8):
                if _w(t_right) <= cap or t_right.get_fontsize() <= right_floor:
                    break
                t_right.set_fontsize(max(
                    right_floor,
                    t_right.get_fontsize() * max(0.6, cap / max(_w(t_right),
                                                                1e-6))))
        avail = span - (_w(t_right) * TEXT_SLACK if t_right is not None
                        else 0.0) - gap_frac * span
        if avail <= 0:
            return
        w = _w(t_title) * TEXT_SLACK
        for _ in range(8):
            if w <= avail:
                return
            fs = t_title.get_fontsize() * max(0.55, avail / max(w, 1e-6))
            if fs <= floor:
                t_title.set_fontsize(floor)
                break
            t_title.set_fontsize(fs)
            w = _w(t_title) * TEXT_SLACK
        # Still over at the floor: trim, with an ellipsis so it reads as
        # trimmed rather than as a title someone forgot to finish.
        #
        # All the way down, including to a bare ellipsis. There used to be a
        # six-character floor, which sounds like restraint and is really a
        # promise this function cannot keep: on a row narrow enough that the
        # stamp at ITS floor leaves a fifth of an inch, six characters are
        # wider than the gap and the two print through each other -- which is
        # the one thing this exists to stop. An ellipsis alone says the row is
        # full, which is true, and is legible in a way an overprint is not.
        txt = t_title.get_text()
        while txt and _w(t_title) * TEXT_SLACK > avail:
            txt = txt[:-2]
            t_title.set_text((txt.rstrip() + "\u2026") if txt.strip()
                             else "\u2026")
    except Exception:
        return


# The clear air the minimal row keeps between its type and the image edge.
LITE_GUTTER_IN = 0.22

# How far the lowest blue row's CENTER must sit above the hairline, in ems of
# its own size. Measured in DejaVu Sans: the descenders of the byline ("y",
# "J") reach 0.46 em below the center, so the 0.50 that suited an all-caps
# "FROSTBYTE" left under half a point over a 0.9 pt rule, and on a short
# figure the rule ran through them. 0.58 leaves about a point of air.
LITE_BRAND_CLEAR_EM = 0.58


# THE MINIMAL ROW SAYS ITS SOURCES SHORT. A blended surface analysis names
# eight of them, and at full length ("RAP RUN 17Z · RTMA RUN 17Z · GFS RUN
# 12Z · RRFS RUN 15Z · NDBC BUOY · METAR · IEM MESONETS · WPC SFC ANALYSIS")
# the list plus the valid time filled the row and the title beside it was cut
# to "Southe…" (Evan, 2026-09-28: "shorten it so the title fits"). Every
# source stays named; each just says less: a model run is its model and hour,
# an obs network its short name. The broadcast plate's chip keeps the long
# form -- it has room, and drops whole sources off the end when it does not.
_SHORT_SOURCE = {"NDBC BUOY": "NDBC", "IEM MESONETS": "IEM",
                 "WPC SFC ANALYSIS": "WPC", "NWS WATCHES/WARNINGS": "NWS WWA",
                 "SPC WATCH BOXES": "SPC WATCHES",
                 "SPC SIG-SEVERE HATCH": "SPC SIG HATCH"}
_RUN_LABEL = re.compile(r"^(\S+) RUN (\d{2}Z)$")


def compact_stamp(stamp):
    """`stamp` (take_stamp's ' · ' list) in the minimal row's short form."""
    out = []
    for part in str(stamp or "").split(" · "):
        part = part.strip()
        if not part:
            continue
        part = _RUN_LABEL.sub(r"\1 \2", part)
        part = _SHORT_SOURCE.get(part, part)
        if part.startswith("METAR ("):
            part = "METAR"
        if part not in out:
            out.append(part)
    return " · ".join(out)


def draw_lite_banner(fig, title, sub_text, left, right, *, stamp=None,
                     accent=BANNER_ACCENT, top=0.995, brand=None,
                     exact_span=False):
    """The on-screen header: a title, a valid time, and a hairline.

    The broadcast plate is right for a file that leaves the app -- it is what
    identifies the product as ours on someone else's screen. It is wrong for a
    chart being read INSIDE the app, where it spends the better part of an inch
    on gloss, an emblem and a byline that the window has already established.

    But "no header" was wrong too: a chart with no title is a chart you cannot
    screenshot, cannot describe, and cannot tell apart from the one you looked
    at thirty seconds ago. So this is the middle: one row of text, flat, no
    plate, no emblem, no byline -- title left, valid time right, a hairline
    under it for structure.

    Aligned to the MAP's edges rather than the figure's where it can be, so the
    title starts where the data starts. A title flush to the figure edge while
    the map is inset by 6% reads as a mistake even when nobody can say why.

    ``exact_span`` keeps `left`..`right` as given instead of snapping to the
    largest axes -- for a panel grid with no one map to line up with (the
    Skew-T spans its diagram through its hodograph).

    ``brand`` is a second row under the valid time, in the same accent type at
    the same size, regular weight, flush with the map's right edge (Evan,
    2026-09-19, of the charts the Charts page pre-builds in this look: "i want
    FROSTBYTE written in the light blue text at the top right ... on a new row
    below the existing blue text. same text size, no bold"). The plate that
    used to say whose chart this is went with the broadcast look; the default
    carries both halves of that credit back in one short row -- Evan,
    2026-09-22: "put my credentials to the left of the FROSTBYTE text with
    those separating dots" -- and it costs no height: the band under the
    first row was empty. None draws nothing, which is every caller that does
    not ask.
    """
    fw = float(fig.get_figwidth()) or 1.0
    # One size that holds across an 18-inch product and a 6-inch inset, capped
    # so a wide figure does not turn the title back into a headline. In the
    # pane look the plate has 0.7 of its inches and the rest of the type kept
    # its points, so this row -- the one size reckoned from the WIDTH -- is
    # given the same boost, or the header would be the only small print left.
    fs = max(8.0, min(13.0, 0.72 * fw * _fb_pane.type_boost()))
    x0, x1 = float(left), float(right)
    if not exact_span:
        try:
            boxes = [a.get_position() for a in fig.axes if a.get_visible()]
            # ...but never a full-bleed backdrop. The anti-tamper texture is an
            # axes across the whole figure, so where it is drawn it IS "the
            # largest", and the row lined up with the image edges instead of the
            # map -- see fb_watermark.set_visible, which hides it for this look.
            boxes = [p for p in boxes if not (p.x0 <= 0.002 and p.x1 >= 0.998)]
            if boxes:
                main = max(boxes, key=lambda p: p.width * p.height)
                if main.width > 0.4:            # a real map, not a colorbar
                    x0, x1 = main.x0, main.x1
        except Exception:
            pass
    # A MARGIN, whatever happened above. Falling back to the figure's own
    # edges puts the title's first letter and the stamp's last one hard
    # against the border, with their ink shaved by the crop -- Evan,
    # 2026-09-20: "you could just put in a tiny indention or margin in between
    # the edge of the product and the text itself". Quoted in inches so it
    # looks the same on an 18-inch product and a 7-inch inset, and it only
    # ever pulls the row IN.
    gut = min(0.04, max(0.006, LITE_GUTTER_IN / fw))
    x0, x1 = max(x0, gut), min(x1, 1.0 - gut)

    y = top - LITE_BAND * 0.62
    t_title = fig.text(x0, y, (title or "").strip(), color='white', fontsize=fs,
                       fontweight='bold', ha='left', va='center', zorder=40)
    right_bits = [b for b in (compact_stamp(stamp), (sub_text or '').strip()) if b]
    t_right = None
    if right_bits:
        t_right = fig.text(x1, y, '   ·   '.join(right_bits), color=accent,
                           fontsize=fs * 0.86, ha='right', va='center',
                           zorder=40)
    rule_y = y - LITE_BAND * 0.42
    # A long title takes TWO ROWS before it takes an ellipsis (Evan,
    # 2026-09-21: "give the white text two rows instead of letting it get
    # truncated at the end"). The band has the height -- the blue side
    # already stacks two rows in it.
    _wrap_title_rows(fig, t_title, t_right, x0, x1, top, rule_y)
    # Both are placed; now make sure they do not occupy the same inch.
    _fit_header_row(fig, t_title, t_right, x0, x1)
    if (brand or "").strip():
        if brand.strip() == "FROSTBYTE":
            brand = LITE_BRAND
        # AFTER the fit, so "same size" means the size the first row ended up
        # at and not the one it started with. The row goes one line under the
        # first; on a short figure, where a line is more of the band than
        # that, both rows ride up together until the second clears the rule
        # -- and where even that is more than the band holds, both shrink
        # together, because the one thing asked of the brand row is that it
        # match the first. Multi-line brand strings (e.g. LITE_BRAND_THICKNESS
        # with its DOI citation on row 3) stack each line down from the first.
        brand_lines = [b.strip() for b in brand.strip().split('\n') if b.strip()]
        fs_r = t_right.get_fontsize() if t_right is not None else fs * 0.86
        fh_pt = (float(fig.get_figheight()) or 1.0) * 72.0
        room = (min(float(top), 1.0) - rule_y) * fh_pt - 2.0
        n_rows = (1 if t_right is not None else 0) + len(brand_lines)
        ratio = 1.0 + (n_rows - 1) * 1.28 + LITE_BRAND_CLEAR_EM
        if t_right is not None and ratio * fs_r > room:
            fs_r = max(5.0, room / ratio)
            t_right.set_fontsize(fs_r)
        step = 1.28 * fs_r / fh_pt
        clear = LITE_BRAND_CLEAR_EM * fs_r / fh_pt
        y_lowest = y - len(brand_lines) * step if t_right is not None else y - (len(brand_lines) - 1) * step
        lift = max(0.0, rule_y + clear - y_lowest)
        if lift and t_right is not None:
            t_right.set_y(y + lift)
        y_top = y + lift
        for i, b_line in enumerate(brand_lines):
            y_line = y_top - (i + 1) * step if t_right is not None else y_top - i * step
            fig.text(x1, y_line, b_line, color=accent,
                     fontsize=fs_r, fontweight='normal', ha='right', va='center',
                     zorder=40)
    # Hairline. Low alpha on purpose: it is there to separate the title from
    # the map, not to draw attention to itself.
    line = fig.add_artist(_mlines.Line2D(
        [x0, x1], [rule_y, rule_y],
        transform=fig.transFigure, color=accent, alpha=0.45, lw=0.9,
        zorder=40))
    return line


def banner_enabled():
    """True unless FB_BANNER_THEME=0 turns the broadcast banner off. The banner
    is now the house header for the whole map family, so it has to be the
    DEFAULT: the GUI launches every product as a plain subprocess and would
    otherwise keep rendering the old flat gel bar. Read live (not cached at
    import) so a caller can flip it between figures."""
    return _os.environ.get('FB_BANNER_THEME', '1') not in ('0', 'false', 'False')


def _banner_gloss(base_color, n_points=256):
    """The state maps' hand-tuned 'hard gel' stops (create_aggressive_gloss),
    returned as an (n, 1, 3) image so imshow lays it down as horizontal bands.

    The state-maps cyan and the black sub-bar keep their verbatim presets; every
    other accent — including the house #00BFFF — derives its ramp in HSV, which
    is what keeps the bar saturated blue instead of opening on the presets' pale
    white-cyan highlight."""
    if base_color == STATE_MAP_ACCENT:
        stops = ((0.82, 0.97, 1.00), (0.00, 0.68, 0.94),
                 (0.00, 0.39, 0.62), (0.13, 0.63, 0.88))
    elif base_color in ('black', '#000000'):
        stops = ((0.4, 0.4, 0.4), (0.1, 0.1, 0.1), (0.0, 0.0, 0.0), (0.15, 0.15, 0.15))
    else:
        import colorsys
        rgb = mcolors.to_rgb(base_color)
        h, s, v = colorsys.rgb_to_hsv(*rgb)
        stops = (colorsys.hsv_to_rgb(h, max(0.0, s - 0.30), min(1.0, v * 1.5)),
                 rgb,
                 colorsys.hsv_to_rgb(h, min(1.0, s + 0.10), v * 0.70),
                 colorsys.hsv_to_rgb(h, s, min(1.0, v * 1.10)))
    c_top, c_mid_upper, c_mid_lower, c_bot = stops
    half = n_points // 2
    cols = [np.concatenate([np.linspace(c_top[i], c_mid_upper[i], half),
                            np.linspace(c_mid_lower[i], c_bot[i], half)]) for i in range(3)]
    return np.stack(cols, axis=-1).reshape(2 * half, 1, 3)


def _bar(fig, x, y, w, h, base_color, shine_alpha=0.6, shine_y=0.97, zorder=30):
    """One glossy banner bar: gradient fill plus the thin top shine line. Square
    corners (the bars butt against each other), drawn in its own transparent
    axes so the gradient can stretch to fill."""
    axb = fig.add_axes([x, y, w, h], zorder=zorder)
    axb.set_axis_off(); axb.set_xlim(0, 1); axb.set_ylim(0, 1)
    axb.imshow(_banner_gloss(base_color), aspect='auto', extent=[0, 1, 0, 1], zorder=1)
    axb.plot([0, 1], [shine_y, shine_y], color='white', alpha=shine_alpha,
             lw=1.0, transform=axb.transAxes, zorder=3)
    return axb


def text_frac_w(fig, s, fs, weight='bold'):
    """Width of `s` at `fs` points as a figure fraction, MEASURED with the
    renderer rather than estimated. The per-character estimate used elsewhere
    (~0.62 em) is tuned for mixed case and runs ~12% short on the banner's
    all-caps titles, which lets the longest ones overflow the bar. Falls back to
    a caps-tuned estimate if the backend can't hand out a renderer."""
    t = fig.text(0.0, -1.0, s, fontsize=fs, fontweight=weight)
    try:
        w = t.get_window_extent(renderer=fig.canvas.get_renderer()).width
        return w / (fig.get_size_inches()[0] * fig.dpi)
    except Exception:
        return (len(s) * fs * 0.72) / (fig.get_size_inches()[0] * 72.0)
    finally:
        t.remove()


def _wrap_rows(fig, text, avail, sizes):
    """Greedy two-row wrap: the largest size in `sizes` whose wrap fits `avail`
    (figure fraction), measured per row. Falls back to the smallest size."""
    for fs in sizes:
        rows, cur = [], ''
        for word in text.split(' '):
            trial = (cur + ' ' + word).strip()
            if not cur or text_frac_w(fig, trial, fs) <= avail:
                cur = trial
            else:
                rows.append(cur); cur = word
        if cur:
            rows.append(cur)
        if len(rows) <= 2 and max(text_frac_w(fig, r, fs) for r in rows) <= avail:
            return rows, fs
    return [text], sizes[-1]



def _caps(text):
    """Upper-case for the banner, keeping micrometers as µm: 'µ'.upper() is
    the Greek capital Mu, which prints as an M -- '(7.3µm)' came out
    '(7.3MM)'."""
    return ((text or '').upper().replace('\u039cM', '\u00b5m')
            .replace('\u039c', '\u00b5'))

def draw_banner(fig, title, sub_text, left, right, *, stamp=None, icon=None,
                accent=BANNER_ACCENT, map_top=None, top=0.995,
                byline="created by: Evan J. Lane", h_in=None, min_in=0.95,
                inner_left=None, inner_right=None,
                lite_brand="Chart by Evan J. Lane  ·  FROSTBYTE"):
    """Draw the broadcast banner spanning `left`..`right` (figure fractions),
    hanging from `top`.

    title    -- uppercased into the cyan bar, auto-fit (wraps to two rows only
                if it won't fit at the size floor).
    sub_text -- the valid/generated time, in the black sub-bar.
    stamp    -- OFFICIAL time for the right-hand chip (e.g. 'ISSUED 19Z',
                'RAP RUN 21Z', 'OBS 12Z'). None -> no chip is drawn.
    inner_left / inner_right
             -- the SAFE box for everything drawn ON the banner (emblem, title,
                time, chip, byline). The bars themselves still span left..right,
                so the banner bleeds to the image edges while its contents stay
                inside the region a product's side-crop keeps. Default: the bar
                span, i.e. no distinction.
    icon     -- pre-rasterized RGBA emblem for the bezel; None falls back to
                drawn text so a missing emblem can't blank the corner.
    map_top  -- top edge of the content below (a map's drawn y1). The banner
                shrinks rather than overrunning it.
    lite_brand
             -- the MINIMAL look only: a word for draw_lite_banner's second
                row (see its `brand`). The broadcast plate carries the emblem
                and never reads this.

    h_in     -- banner height. Default: H_PER_WIDTH of the figure's WIDTH, so a
                30-inch Skew-T canvas gets the same-looking banner as an 18-inch
                map instead of a ribbon half the size.

    Two clamps keep the port honest on figures the state maps never see: the
    bezel shrinks the banner rather than running off the figure's left edge,
    and the banner shrinks rather than overrunning `map_top`."""
    if lite():
        if lite_brand and str(lite_brand).strip() == "FROSTBYTE":
            lite_brand = LITE_BRAND
        _brand = lite_brand
        if _brand is None or _brand == LITE_BRAND:
            t_low = str(title or "").lower()
            if "thickness" in t_low or "1000-500" in t_low or "1000–500" in t_low or "1000 - 500" in t_low:
                _brand = LITE_BRAND_THICKNESS
        return draw_lite_banner(fig, title, sub_text, left, right,
                                stamp=stamp, accent=accent, top=top,
                                brand=_brand)
    fw, fh = fig.get_size_inches()
    if h_in is None:
        h_in = default_h_in(fig)
    if icon is None:
        icon = load_emblem()

    # --- Banner height: the state maps' proportions (tall title bar over a
    #     shorter sub-bar), clamped so the square bezel fits the left margin
    #     and the whole thing clears the content below. ---
    # Only clamp to the left margin when the caller left room for an OUTSIDE
    # bezel. A full-bleed banner (left == 0) always nests its bezel, so the
    # margin says nothing about how tall the banner may be.
    left_room_in = left * fw - 0.03
    if left > 0.02 and left_room_in < h_in:
        h_in = max(left_room_in, min_in)
    if map_top is not None:
        room_in = (top - (map_top + 0.004)) * fh
        if room_in < h_in:
            h_in = max(room_in, min_in)
    banner_h = h_in / fh
    title_h = banner_h * 0.62
    sub_h = banner_h - title_h
    sub_y = top - banner_h
    title_y = sub_y + sub_h
    bar_x0 = left
    bar_w = max(right - left, 0.20)
    in_l = bar_x0 if inner_left is None else inner_left
    in_r = (bar_x0 + bar_w) if inner_right is None else inner_right

    # --- Emblem bezel: square in inches, right edge flush at the safe box's
    #     left. When the margin can't take it, it rides just OVER that edge (a
    #     hair left of it, so no sliver of bar peeks out beside the rim) and the
    #     title starts after it. ---
    bez_w = (banner_h * fh) / fw
    bez_x = in_l - bez_w
    nested = bez_x < max(bar_x0, 0.0) + 0.002
    if nested:
        bez_x = max(bar_x0, in_l - 0.11 / fw, 0.0)
    # Paddings in INCHES (scaled off the banner) rather than figure fractions —
    # a fraction of a 30-inch canvas is nearly twice the gap it is on an 18-inch
    # one, which is what made the wide products look differently proportioned.
    gap_x = (0.12 * h_in) / fw
    text_x = (bez_x + bez_w + gap_x) if nested else (in_l + gap_x)
    # Two type scales. FULL is what this canvas's natural banner would carry
    # (28 pt on the map family's 18-inch figure, proportionally more on the
    # Skew-T's wide canvas); FIT is what the bar actually drawn can hold. Take
    # the smaller: a banner squeezed for map clearance keeps filling its bar
    # instead of rattling around in it, and a full-size banner never overfills.
    pt = h_in * 72.0                      # this banner's height in points
    full_pt = default_h_in(fig) * 72.0    # the canvas's natural banner height

    # --- Title bar (cyan gloss) ---
    _bar(fig, bar_x0, title_y, bar_w, title_h, accent, shine_alpha=0.60, shine_y=0.97)
    main = _caps(title)
    avail = (in_r - gap_x) - text_x
    ts_full = max(9, int(round(min(0.41 * 0.62 * full_pt, 0.62 * title_h * fh * 72))))
    ts = ts_full
    while ts > max(9, int(ts_full * 0.45)) and text_frac_w(fig, main, ts) > avail:
        ts -= 1
    if text_frac_w(fig, main, ts) <= avail:
        rows = [main]
    else:
        ladder = tuple(range(int(ts_full * 0.58), max(8, int(ts_full * 0.35)), -1))
        rows, ts = _wrap_rows(fig, main, avail, ladder or (ts,))
    step = title_h / len(rows)
    for i, row in enumerate(rows):
        fig.text(text_x, title_y + title_h - (i + 0.5) * step, row,
                 color='white', fontsize=ts, fontweight='bold', ha='left', va='center',
                 zorder=33, path_effects=[pe.withStroke(linewidth=max(2, ts / 14.0),
                                                        foreground='black')])

    # --- Sub-bar (black gloss): the valid/generated time, byline to the right ---
    _bar(fig, bar_x0, sub_y, bar_w, sub_h, 'black', shine_alpha=0.30, shine_y=0.95)
    sub_cy = sub_y + sub_h / 2
    ss = max(8, int(round(min(0.34 * 0.38 * full_pt, 0.55 * sub_h * fh * 72))))

    # --- Right chip: the OFFICIAL time and the DATA BEHIND THE CHART. Drawn
    #     only when the caller knows one — an empty right end beats a chip that
    #     says nothing. The chip and byline are placed BEFORE the sub-bar text so
    #     that text can be fitted against them: the specialty plots hand over
    #     long qualifier lines (the locator's 'click anywhere · → briefing ·
    #     meteogram · ...') that otherwise run straight under the byline and off
    #     the edge.
    #
    #     The chip used to carry one model run and nothing else, which under-sold
    #     every blended product — a surface analysis that is RAP + HRRR + RTMA +
    #     METAR + NDBC + WPC fronts said only 'RAP RUN 11Z'. It now carries the
    #     whole source list (see note_source), so the type SHRINKS to fit rather
    #     than the list being truncated: a six-source chip is wide and small, a
    #     one-source chip looks exactly as it always did. ---
    byline_x = in_r - gap_x
    sub = _caps(sub_text)
    if stamp:
        chip = str(stamp).upper()
        cs = max(8, min(ss, int(round(0.29 * 0.38 * full_pt))))
        pad_w = (0.16 * h_in) / fw
        # A long source list may eat at most this much of the safe box; the
        # sub-bar's own time text and the byline own the rest. That share used
        # to be a flat 0.62, which on a small canvas (a 6-inch inset) left the
        # valid time less room than it needs now that it carries the weekday,
        # the year and the local clock as well as Z -- and the time was what
        # got ellipsized. So the chip is also held to what the time leaves
        # over. It degrades WELL under that: it drops whole sources off the
        # end (below) and the run behind the field survives, which is a better
        # thing to lose than the end of the time. Never below 0.22 of the box,
        # or a chart with a busy source list would show no chip at all.
        box_w = max(in_r - text_x, 0.10)
        chip_max_w = min(0.62 * box_w,
                         max(box_w - text_frac_w(fig, sub, 8) - 2 * gap_x,
                             0.22 * box_w))
        while cs > 5 and text_frac_w(fig, chip, cs) + pad_w > chip_max_w:
            cs -= 1
        # Floor reached and still too wide (a narrow product with a long list):
        # drop whole sources off the END rather than shrink into illegibility —
        # the run that carries the field leads the list and survives.
        while (' · ' in chip.rstrip('…')
               and text_frac_w(fig, chip, cs) + pad_w > chip_max_w):
            chip = chip.rstrip('…').rsplit(' · ', 1)[0] + ' …'
        bw = text_frac_w(fig, chip, cs) + pad_w
        bh = sub_h * 0.72
        bx = in_r - bw - (0.09 * h_in) / fw
        _bar(fig, bx, sub_cy - bh / 2, bw, bh, accent,
             shine_alpha=0.55, shine_y=0.95, zorder=33)
        fig.text(bx + bw / 2, sub_cy, chip, color='white', fontsize=cs, fontweight='bold',
                 ha='center', va='center', zorder=34,
                 path_effects=[pe.withStroke(linewidth=max(1.2, cs / 6.0), foreground='black')])
        byline_x = bx - gap_x
    sub_limit = byline_x - gap_x
    if byline:
        bys = max(7, min(int(round(ss * 0.7)), int(round(0.22 * 0.38 * full_pt))))
        by_w = text_frac_w(fig, byline, bys, weight='normal')
        # The byline is a credit; the valid time is information. Since the time
        # grew to carry the weekday, the year and the local clock as well as Z
        # (see fb_valid_time), the two can want the same inch on a narrow
        # product -- and what used to give was the END OF THE TIME, ellipsized
        # by the loop below. Wrong way round: the emblem in the bezel already
        # says whose chart this is, and a truncated valid time is one you have
        # to guess at. So the credit stands down when the time needs its room,
        # which on the wide products is never.
        if text_frac_w(fig, sub, 8) <= (byline_x - by_w - gap_x) - text_x:
            fig.text(byline_x, sub_cy, byline, color='#9AA0A6', fontsize=bys,
                     ha='right', va='center', zorder=34)
            sub_limit = byline_x - by_w - gap_x

    # --- Sub-bar text, fitted into whatever the chip and byline left ---
    avail_sub = max(sub_limit - text_x, 0.05)
    while ss > 8 and text_frac_w(fig, sub, ss) > avail_sub:
        ss -= 1
    while len(sub) > 8 and text_frac_w(fig, sub, ss) > avail_sub:
        sub = sub[:-2].rstrip(' ·-—|') + '…'
    fig.text(text_x, sub_cy, sub, color='white', fontsize=ss,
             fontweight='bold', ha='left', va='center', zorder=33)

    # --- Emblem bezel (drawn last so its rim covers the bars' left edge) ---
    fig.add_artist(FancyBboxPatch(
        (bez_x, sub_y), bez_w, banner_h,
        boxstyle=f"round,pad=0,rounding_size={(0.12 * h_in) / fw:.4f}",
        facecolor='black', edgecolor=accent, linewidth=max(3, 3 * h_in / 1.52),
        transform=fig.transFigure, zorder=35, mutation_aspect=1.0, clip_on=False))
    global LAST_BOTTOM
    LAST_BOTTOM = sub_y            # the side-crop reads this to skip banner rows
    pad_in = 0.092 * h_in          # emblem inset, same share of the bezel as before
    if icon is not None:
        iax = fig.add_axes([bez_x + pad_in / fw, sub_y + pad_in / fh,
                            bez_w - 2 * pad_in / fw, banner_h - 2 * pad_in / fh],
                           zorder=36)
        iax.imshow(icon, interpolation='antialiased')
        iax.axis('off'); iax.patch.set_alpha(0.0)
    else:
        fig.text(bez_x + bez_w / 2, sub_y + banner_h / 2, "FROST\nBYTE", color='white',
                 fontsize=max(9, int(round(0.19 * pt))), fontweight='bold',
                 ha='center', va='center', zorder=36)


def split_legacy_title(text):
    """Split a one-line legacy title into (title, sub) for the two-tier banner.

    The specialty plots grew up with a single title string that folds the
    qualifier in behind a separator — 'MJO — OMI Phase Diagram   ·   last 40
    days' or 'Meteogram for KATL (Generated at: ... UTC)'. The head becomes the
    cyan bar, the tail the sub-bar. Anything without a separator stays whole."""
    t = (text or '').strip()
    m = re.match(r'^(.*?)\s*\((Generated[^)]*)\)\s*$', t, re.I)
    if m:
        return m.group(1).strip(), m.group(2).strip()
    for sep in ('   ·   ', '  ·  ', ' · ', '  —  ', '  |  '):
        if sep in t:
            head, tail = t.split(sep, 1)
            return head.strip(), tail.replace(sep, ' · ').strip()
    return t, ''


def content_top(fig):
    """Top edge of what the figure already draws, in figure fraction.

    Axes POSITIONS alone under-report it: a panel title sits ABOVE its axes'
    box, so a stack that clears the banner on paper still gets its titles
    printed underneath it (the ENSO and teleconnection charts' 'latest ...'
    lines). The title's transform already carries matplotlib's title pad, so
    measuring the text pre-draw gives the real top. Only the three titles are
    measured — a full tight bbox would also pick up an annotation parked high
    in the axes and grow the figure for nothing."""
    top = 0.0
    try:
        renderer = fig.canvas.get_renderer()
    except Exception:
        renderer = None
    inv = fig.transFigure.inverted()
    for ax in list(fig.axes):
        try:
            top = max(top, ax.get_position().y1)
        except Exception:
            continue
        if renderer is None:
            continue
        for t in (getattr(ax, 'title', None), getattr(ax, '_left_title', None),
                  getattr(ax, '_right_title', None)):
            if t is None or not t.get_text() or not t.get_visible():
                continue
            try:
                bb = t.get_window_extent(renderer=renderer)
                top = max(top, inv.transform((bb.x1, bb.y1))[1])
            except Exception:
                pass
    return top


# The text the minimal look's second blue row carries: Evan's byline, then the
# brand, in one row with the house dot separator (Evan, 2026-09-22: "put my
# credentials to the left of the FROSTBYTE text with those separating dots").
# Both the map family and the specialty family (tropical, meteograms, ...)
# read this brand for their minimal charts.
LITE_BRAND = "Chart by Evan J. Lane  ·  FROSTBYTE"

# Evan, 2026-09-22: on the 1000 - 500 mb thickness chart (the boxology chart),
# the brand row carries the academic citation to the Zenodo preprint archive.
# The FROSTBYTE brand stays on the second row with Evan's name, and the year
# and DOI get their own third row.
LITE_BRAND_THICKNESS = (
    "Chart by Evan J. Lane  ·  FROSTBYTE\n"
    "2026 · doi:10.5281/zenodo.22844862"
)
LITE_BRAND_BOXOLOGY = LITE_BRAND_THICKNESS


def _draw_top_lite(fig, title, sub, *, stamp=None, accent=BANNER_ACCENT):
    """The minimal header for a WHOLE-FIGURE product — the specialty family's
    half of what draw_glass_map_header does for the maps.

    The map family has had a minimal look since the Saved-look dropdown; this
    family had nothing. Worse than nothing, in fact: draw_title_plate and the
    other legacy headers hand off to draw_top_banner as soon as the banner is
    enabled, and under FB_LITE this returned None, so a tropical track, an
    intensity chart or a landfall board saved in the minimal look came out
    with NO header at all — no title, no valid time, no mark of whose it was.

    Same row the maps wear (Evan, 2026-09-19, of the surface forecast chart:
    "build a minimal option for these products too, base it on this here"):
    title left in white, run and valid time right in the accent, FROSTBYTE on
    its own row under them, hairline across.

    The band it needs is the one the product already reserved for the plate,
    so the content is grown INTO it first, exactly as the capture path does.
    A figure whose content reaches the top instead GROWS by the band, which is
    what the broadcast path does with its own height — a hand-tuned panel grid
    survives being slid down and does not survive being rescaled.
    """
    try:
        import fb_figcapture
        fb_figcapture._reclaim_header_space(fig)
    except Exception:
        pass
    fh = float(fig.get_size_inches()[1]) or 1.0
    band_in = LITE_BAND * fh
    try:
        c_top = content_top(fig)
    except Exception:
        c_top = 0.0
    room_in = (1.0 - c_top) * fh
    if room_in < band_in:
        try:
            make_room_on_top(fig, band_in - room_in)
        except Exception:
            pass
    # ANCHOR THE CROP. This family saves itself with bbox_inches='tight' and
    # pad_inches=0, so whatever sits furthest out BECOMES the image edge: the
    # row is placed with 3% of clear air above it and 4% to its right, and the
    # tight box trims every pixel of both, printing the title and FROSTBYTE
    # hard against the border with their ink shaved. The broadcast plate never
    # showed it because its BARS run to the figure edges and the crop lands on
    # them. So the minimal look gets the same thing in the figure's own color:
    # invisible where it is drawn, and the one artist that says where the edges
    # of the image are.
    #
    # It reaches under the FOOT of the chart as well (Evan, 2026-09-19: "the
    # legend's bottom boundary is flush with the edge of the product, give it
    # a little bit of extra background space below the legend"). Same trim,
    # other end: the intensity chart pulls its legend up until an eighth of an
    # inch of figure is left below it, and the tight box took every pixel of
    # that too. The broadcast look never showed it because its background
    # texture and watermark run the full figure and stop the crop; drop those
    # and the legend's own border becomes the border of the product.
    #
    # Measured off what is actually drawn, not off y=0: this runs after the
    # products have placed their legends and footers, and a footer hanging
    # below the figure would otherwise take the gutter back with it.
    try:
        _foot = 0.0
        try:
            _tb = fig.get_tightbbox(fig.canvas.get_renderer())
            _foot = min(0.0, float(_tb.y0) / fh)
        except Exception:
            pass
        _foot -= LITE_FOOT
        _band = _mpatches.Rectangle(
            (0.0, _foot), 1.0, 1.0 - _foot,
            transform=fig.transFigure, facecolor=fig.get_facecolor(),
            edgecolor='none', zorder=-5)
        fig.add_artist(_band)
    except Exception:
        pass
    return draw_lite_banner(fig, title, sub, 0.0, 1.0, stamp=stamp,
                            accent=accent, top=1.0, brand=LITE_BRAND)


# ---------------------------------------------------------------------------
# BOTH LOOKS, ONE RUN
#
# Evan, 2026-09-19: "I'd like for both of them to already exist and have the
# option of choosing". The two looks differ by a header, not by a datum, so
# rendering the storm twice to get them would be paying four minutes for seven
# hundredths of a second of work: the fetch, the merge and the plotting are the
# cost, and they are already done by the time the first save happens.
#
# So a product saves ONCE and gets two files. The broadcast plate keeps the
# name the product chose -- every watcher, rota, deck and scan already reads it
# -- and the minimal twin lands beside it wearing MIN_SUFFIX.
#
# What makes the swap safe is that the drawers hand over the two things needed
# to undo themselves: a marker taken BEFORE the header went on (see mark), and
# a closure that draws the OTHER look from the same arguments. Nothing is
# reconstructed by guesswork, and after the twin is written the figure is put
# back the way the product left it, so a product that saves again gets what it
# drew rather than what this did to it.
MIN_SUFFIX = '_min'

# OFF by default since 2026-09-20. For a day, a run wrote both looks and the
# dropdown picked which was OPENED -- which meant every product cost twice the
# disk, a product made before the twin existed still opened in the look you did
# not ask for, and "make me the minimal one" was answered by making both and
# choosing afterwards. Evan: "whats up with this twin crap when it should only
# be making what I'm requesting, the minimal version."
#
# So the look is a property of the RENDER again: the GUI puts FB_LITE=1 on the
# child when the Saved look is Minimal (_saved_look_env) and the product comes
# out minimal, under its own name, alone. FB_BOTH_LOOKS=1 still turns the twin
# machinery on for anything that genuinely wants both from one fetch.
#
# Also off inside fb_figcapture: an in-app render is a view, not a deliverable,
# and writes no file to have a twin of.
_BOTH = _os.environ.get('FB_BOTH_LOOKS', '') in ('1', 'true', 'True')


def both_looks():
    return bool(_BOTH) and not lite()


def set_both_looks(on):
    """Turn the twin save off (or on) for THIS process.

    The GUI holds this module too -- every engine it renders in-process
    imports it -- and its own figures are views, not deliverables: 💾 Save
    re-renders at full size in a lane of its own, and that child is where the
    twin belongs. Children read FB_BOTH_LOOKS from the environment, so
    switching it off here does not follow them out."""
    global _BOTH
    _BOTH = bool(on)


def _counts(fig):
    return (len(fig.texts), len(fig.artists), len(fig.patches),
            len(fig.lines), len(fig.axes))


def _added_since(fig, before):
    """The artists this figure gained since `before` — the objects, not a
    position.

    A position is what mark()/replace_legacy_header use, and it is right for
    them: they lift the legacy header the instant after it is drawn, when
    nothing else has been added yet. A TWIN is lifted at SAVE time, after the
    product has drawn its cone, its panel and its legend on top, and "remove
    everything after index n" would take all of that with it. It did, and
    test_tropical_core caught it: the invest panel vanished from the figure
    the moment the twin was written."""
    n_t, n_a, n_p, n_l, n_ax = before
    return (list(fig.texts[n_t:]), list(fig.artists[n_a:]),
            list(fig.patches[n_p:]), list(fig.lines[n_l:]),
            list(fig.axes[n_ax:]))


def note_look(fig, before, draw_lite, draw_plate):
    """Record how to redraw this figure's header in either look.

    `before` is a _counts() reading from just before the header was drawn; the
    header's own artists are worked out from it here, once, while nothing else
    has landed on the figure yet. The two callables each draw one look onto a
    figure those artists have been taken off. Called by the drawers themselves
    -- a header nobody recorded simply does not get a twin, which is the right
    answer for one this module does not own.

    Only the HEADER. The other thing the two looks disagree about -- the
    anti-tamper texture and the ghost watermark -- is drawn by the products
    rather than by a header, in a hundred places, so it registers itself where
    it is drawn and _wear toggles it (fb_watermark.set_visible)."""
    if not before:
        # mark() declines under FB_BANNER_THEME=0, which asks for the legacy
        # header on purpose. With nothing to lift, a swap would stack a second
        # header on the first -- so that figure gets no twin.
        return
    try:
        fig._fb_look = (_added_since(fig, before), draw_lite, draw_plate)
    except Exception:
        pass


def _lift(fig, owned):
    """Remove the recorded header artists, and only those."""
    for coll in owned or ():
        for art in list(coll):
            try:
                art.remove()
            except Exception:
                pass


def _wear(fig, want_lite):
    """Put the other look on `fig`. True if it changed."""
    global LITE
    rec = getattr(fig, '_fb_look', None)
    if not rec:
        return False
    owned, draw_lite, draw_plate = rec
    was, LITE = LITE, bool(want_lite)
    try:
        _lift(fig, owned)
        # The anti-tamper furniture is part of the look too, and it is drawn
        # by the PRODUCTS rather than by a header, all over the family -- so
        # it is toggled here, where every swap passes, instead of being
        # recorded at a hundred call sites. Before the redraw, because a look
        # that reclaims the header's band has to be able to SEE past the
        # texture axes to do it (fb_watermark.set_visible).
        try:
            import fb_watermark as _fb_wm
            _fb_wm.set_visible(fig, not want_lite)
        except Exception:
            pass
        before = _counts(fig)
        fig._fb_look = None
        (draw_lite if want_lite else draw_plate)(fig)
        # The look now on the figure owns a different set of artists, and it
        # is the one the NEXT swap has to take off. A drawer that records its
        # own (note_look from inside the callable) has already said which,
        # and it knows about the ones this diff cannot see -- so it wins.
        if getattr(fig, '_fb_look', None) is None:
            fig._fb_look = (_added_since(fig, before), draw_lite, draw_plate)
    except Exception:
        logging.debug("fb_banner: look swap failed", exc_info=True)
        return False
    finally:
        LITE = was
    return True


def _geo_snapshot(fig):
    """Figure size and every laid-out position on it.

    Both looks pay for their header out of the LAYOUT -- the plate grows the
    figure to make room (make_room_on_top), the slim row grows the content
    into the band it does not need. Run a swap cycle without putting that
    back and the figure ends the save taller than the product built it, so a
    product that saves twice gets a second image that does not match its
    first. Cheap to take, and it is the only thing that makes the twin
    invisible to the code around it."""
    try:
        return (tuple(fig.get_size_inches()),
                [(a, a.get_position().frozen()) for a in fig.axes],
                [(t, t.get_position()) for t in fig.texts],
                [(a, a.get_position()) for a in fig.artists
                 if hasattr(a, 'get_position') and hasattr(a, 'set_position')])
    except Exception:
        return None


def _geo_restore(fig, snap):
    if not snap:
        return
    size, axes, texts, arts = snap
    try:
        fig.set_size_inches(*size, forward=False)
    except Exception:
        pass
    for coll, live in ((axes, set(map(id, fig.axes))),
                       (texts, set(map(id, fig.texts))),
                       (arts, set(map(id, fig.artists)))):
        for obj, pos in coll:
            if id(obj) not in live:
                continue                  # the swap removed it; nothing to put back
            try:
                obj.set_position(pos)
            except Exception:
                pass


def twin_path(path):
    """Where this product's minimal twin goes: the same name plus MIN_SUFFIX.
    None for anything that is not an image path we should be doubling."""
    try:
        stem, ext = _os.path.splitext(str(path))
    except Exception:
        return None
    if ext.lower() not in ('.png', '.jpg', '.jpeg', '.webp'):
        return None
    if stem.endswith(MIN_SUFFIX):
        return None                       # already a twin; do not spiral
    return stem + MIN_SUFFIX + ext


# Set by an engine whose SIDECAR belongs to the look as much as the picture
# does: called with (figure, twin path) right after the twin is written, while
# the figure still wears it. weather_maps registers one for the map family's
# .geo.json, whose pixel box is a property of the layout and so differs
# between the two looks. The path is None for a buffered save, where the twin
# has no name yet -- see take_twin_buf.
TWIN_SAVED_HOOK = None

# The twin of a BUFFERED save, waiting for the name its plate ends up under.
# The map family renders into memory and decides the filename afterwards, by
# which point the figure -- the only thing that can draw the other look -- is
# usually closed. So the swap happens here, where the figure still is, and the
# bytes wait here until the writer says where they go (weather_maps drains
# this from its post-save hook, which is the one thing every one of its save
# sites runs).
_TWIN_BUF = None


def take_twin_buf():
    """The pending buffered twin's bytes, once. None if there is none."""
    global _TWIN_BUF
    buf, _TWIN_BUF = _TWIN_BUF, None
    return buf


def _is_buffer(fname):
    return hasattr(fname, 'write') and not isinstance(fname, (str, bytes))


def install_dual_save():
    """Make Figure.savefig write the minimal twin alongside the plate.

    A wrapper rather than a helper every engine has to call: there are
    twenty-seven modules in this family and well over a hundred save sites,
    and a rule that has to be remembered at each of them is a rule that will
    be missed at some of them. The wrapper does nothing at all to a figure
    with no recorded header, a non-image path, or a twin being written -- so
    the blast radius is exactly "products that wear a FrostByte header".
    """
    try:
        from matplotlib.figure import Figure
    except Exception:
        return
    if getattr(Figure.savefig, '_fb_dual', False):
        return
    _orig = Figure.savefig

    def savefig(self, fname, *args, **kwargs):
        global _TWIN_BUF
        # A pending twin belongs to the save that made it. Cleared here so a
        # buffered one whose plate never reached disk cannot be picked up by
        # the next product's post-save hook and written under ITS name.
        _TWIN_BUF = None
        out = _orig(self, fname, *args, **kwargs)
        if getattr(self, '_fb_twinning', False) or not both_looks():
            return out
        if getattr(self, '_fb_look', None) is None:
            return out
        twin = twin_path(fname)
        # A buffered save gets a buffered twin: the map family renders into
        # memory and names the file afterwards, and the figure -- the only
        # thing that can draw the other look -- is usually closed by then.
        buffered = twin is None and _is_buffer(fname)
        if twin is None and not buffered:
            return out
        self._fb_twinning = True
        snap = _geo_snapshot(self)
        try:
            if _wear(self, True):
                if buffered:
                    import io as _io
                    _b = _io.BytesIO()
                    _orig(self, _b, *args, **kwargs)
                    _TWIN_BUF = _b.getvalue()
                else:
                    _orig(self, twin, *args, **kwargs)
                if TWIN_SAVED_HOOK is not None:
                    try:
                        TWIN_SAVED_HOOK(self, None if buffered else twin)
                    except Exception:
                        logging.debug("fb_banner: twin sidecar hook failed",
                                      exc_info=True)
                # The layout goes back BEFORE the first look does, because a
                # look is SIZED against the layout it finds: the plate reads
                # the content's top edge to work out how tall a bar will fit,
                # and redrawn over the minimal look's reclaimed map it finds
                # no room and comes back a stubby version of itself. Restored
                # first, it measures exactly what it measured the first time
                # and draws itself the same. (Then again afterwards, for the
                # clearance the redraw may buy back out of the map.)
                _geo_restore(self, snap)
                _wear(self, False)        # hand the figure back as it was
                _geo_restore(self, snap)  # ...at the size it was, too
        except Exception:
            logging.debug("fb_banner: twin save failed", exc_info=True)
        finally:
            self._fb_twinning = False
        return out

    savefig._fb_dual = True
    Figure.savefig = savefig


def draw_top_banner(fig, title, sub=None, stamp=None, icon=None,
                    accent=BANNER_ACCENT, gap_in=0.14, split=True,
                    byline="created by: Evan J. Lane"):
    """Full-bleed banner across the top of a whole-figure product.

    The generic entry point for the specialty plots (meteograms, tropical
    tracks, hydrographs, astronomy, wind roses, ...): they all save the entire
    figure, so the banner spans 0..1, sits flush with the top, and the FIGURE
    grows when the content below would otherwise sit under it. Growing rather
    than shrinking keeps hand-tuned panel grids intact.

    `sub` defaults to the tail of a separator-style title (see
    split_legacy_title), then to the generation time — the same thing the map
    family's sub-bar carries."""
    from datetime import datetime, timezone
    if split and not sub:
        title, sub = split_legacy_title(title)
    if not sub:
        sub = datetime.now(timezone.utc).strftime('%d %B %Y %H:%MZ')

    # How to put EITHER look on this figure, from the arguments in hand, so a
    # save can write both (see note_look). Recorded before a single artist
    # goes on, because the marker is what the other look is lifted back to.
    _m = _counts(fig) if mark(fig) else None
    if lite():
        out = _draw_top_lite(fig, title, sub, stamp=stamp, accent=accent)
    else:
        out = _draw_top_plate(fig, title, sub, stamp=stamp, icon=icon,
                              accent=accent, gap_in=gap_in, byline=byline)
    # AFTER the look is on the figure, not before: note_look works out which
    # artists the header owns by diffing against `_m`, and asked too early it
    # owns none of them -- so the twin kept the plate AND wore the slim row.
    note_look(
        fig, _m,
        lambda f, t=title, s_=sub, st=stamp, ac=accent:
            _draw_top_lite(f, t, s_, stamp=st, accent=ac),
        lambda f, t=title, s_=sub, st=stamp, ic=icon, ac=accent, g=gap_in,
        by=byline: _draw_top_plate(f, t, s_, stamp=st, icon=ic, accent=ac,
                                   gap_in=g, byline=by))
    return out


def _draw_top_plate(fig, title, sub, *, stamp=None, icon=None,
                    accent=BANNER_ACCENT, gap_in=0.14,
                    byline="created by: Evan J. Lane"):
    """The broadcast plate across the top of a whole-figure product. Split out
    of draw_top_banner so the look can be re-drawn on a figure it has been
    lifted off -- see note_look."""
    h_in = min(default_h_in(fig), 0.22 * fig.get_size_inches()[1])
    top_in = h_in + gap_in
    try:
        c_top = content_top(fig)
    except Exception:
        c_top = 0.0
    room_in = (1.0 - c_top) * fig.get_size_inches()[1]
    if room_in < top_in:
        try:
            make_room_on_top(fig, top_in - room_in)
        except Exception:
            h_in = max(room_in - gap_in, 0.5)
    draw_banner(fig, title, sub, 0.0, 1.0, top=1.0, stamp=stamp, icon=icon,
                accent=accent, h_in=h_in, min_in=min(0.5, h_in), byline=byline)


def mark(fig):
    """Snapshot what's on the figure right now, so a legacy header block drawn
    after this point can be lifted back off wholesale — see
    replace_legacy_header. Returns None (a no-op marker) when the banner is off.

    This is how the specialty plots convert without surgery: their headers build
    the plate, fit the text, place the emblem and derive layout values that later
    code uses (badge_left, credit_cy, ...). Letting that code run untouched and
    then removing only what it DREW keeps every downstream calculation valid and
    keeps FB_BANNER_THEME=0 rendering exactly as before.

    The minimal look marks too. It used to decline, which left the legacy
    plate on the figure with the slim row nowhere — and now that the row is
    drawn, declining would leave BOTH. Only FB_BANNER_THEME=0, which asks for
    the legacy header on purpose, still gets a no-op marker."""
    if not banner_enabled():
        return None
    return (len(fig.texts), len(fig.artists), len(fig.patches),
            len(fig.lines), len(fig.axes))


def replace_legacy_header(fig, title, sub=None, marker=None, stamp=None,
                          split=False, byline="created by: Evan J. Lane"):
    """Remove everything added since `marker` — the legacy title plate, its
    text, the emblem badge, the byline — and draw the banner in its place.

    Pass byline=None for the families that stamp their credit at the BOTTOM of
    the chart (the tropical tracks, shear and outlook products): the banner
    would otherwise put a second one in the sub-bar.

    In the minimal look the lift is the same and the byline is moot — that row
    has no byline to put one in."""
    if not banner_enabled():
        return
    if marker:
        n_t, n_a, n_p, n_l, n_ax = marker
        for coll, n in ((fig.texts, n_t), (fig.artists, n_a),
                        (fig.patches, n_p), (fig.lines, n_l)):
            for art in list(coll[n:]):
                try:
                    art.remove()
                except Exception:
                    pass
        for extra in list(fig.axes[n_ax:]):
            try:
                extra.remove()
            except Exception:
                pass
    draw_top_banner(fig, title, sub, stamp=stamp, split=split, byline=byline)


def make_room_on_top(fig, h_in):
    """Grow the figure by `h_in` inches at the TOP and slide every existing
    artist down into the original area, leaving an empty band for the banner.

    Used by figures whose content already reaches the canvas edge (the Skew-T,
    once reframe_to_content has baked its tight bbox into [0,1]). Growing beats
    shrinking the content: nothing is rescaled, so a laid-out panel grid keeps
    its proportions and the banner can sit flush with the top of the product
    without ever touching what's below it."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Rectangle, FancyBboxPatch as _FBP
    from matplotlib.text import Text as _Text

    w0, h0 = fig.get_size_inches()
    new_h = h0 + h_in
    f = h0 / new_h                       # old fraction -> new fraction (about y=0)

    # One scale per TWIN GROUP, not per axes. Matplotlib's Axes._set_position
    # writes through to every sibling in the twinned group, so an axes with a
    # twinx()/twiny() partner would otherwise be scaled once for itself and
    # again for its twin -- landing at f**2 while its untwinned neighbours (and
    # any colorbar beside it) sit at f. That reads as one panel mysteriously
    # shrinking and drifting out of alignment with the rest of the stack.
    seen = set()
    for ax in list(fig.axes):
        try:
            twinned = getattr(ax, '_twinned_axes', None)
            group = tuple(twinned.get_siblings(ax)) if twinned is not None else (ax,)
            key = min(id(a) for a in group)
            if key in seen:
                continue
            seen.add(key)
            pos = ax.get_position(original=ax.get_axes_locator() is not None)
            ax.set_position([pos.x0, pos.y0 * f, pos.width, pos.height * f])
        except Exception:
            pass
    for t in list(fig.texts):
        try:
            x, y = t.get_position(); t.set_position((x, y * f))
        except Exception:
            pass
    for a in list(fig.artists) + list(fig.patches) + list(fig.lines):
        try:
            if isinstance(a, Line2D):
                a.set_ydata([v * f for v in np.atleast_1d(a.get_ydata())])
            elif isinstance(a, (_FBP, Rectangle)):
                a.set_y(a.get_y() * f); a.set_height(a.get_height() * f)
            elif isinstance(a, _Text):
                x, y = a.get_position(); a.set_position((x, y * f))
        except Exception:
            pass
    fig.set_size_inches(w0, new_h)
    return f


# ---------------------------------------------------------------------------
# OFFICIAL-TIME STAMPS AND THE SOURCE LIST
# The chip must carry a time the ISSUING CENTER owns, never the moment the
# image was rendered (the sub-bar already shows that) — AND it must name every
# dataset the chart was actually drawn from. A blended surface analysis is RAP
# plus HRRR plus RTMA plus METAR plus NDBC plus the WPC front analysis; a chip
# that says 'RAP RUN 11Z' is not wrong so much as incomplete.
#
# Three ways in, all ONE-SHOT (the banner consumes and clears them, so nothing
# can leak onto the next figure):
#   set_stamp()          — the issuing center's own time ('ISSUED 19Z').
#   note_model_dataset() — free for every model chart, at the THREDDS chokepoint.
#   note_source()        — everything else: obs networks, satellite, analyses,
#                          hand-rolled model feeds (ICON, HRRR-on-S3).
# Register at the point a fetch SUCCEEDS, and drop_source() in the failure path,
# so the chip lists what drew rather than what was attempted.
# ---------------------------------------------------------------------------
_STAMP = None
_SOURCES = []          # ordered, deduped; the chip is ' · '.join of these
_SOURCE_USES = {}      # label -> how many fetches still claim it (see drop_source)


def set_stamp(text):
    """Set the official stamp for the NEXT banner (e.g. 'ISSUED 19Z')."""
    global _STAMP
    _STAMP = (str(text).strip() or None) if text else None


def stamp_pending():
    """True when a product has already set an explicit stamp for the NEXT
    banner. The engine's generic run stamp checks this before filling the slot:
    a center's own clock ('ISSUED 19Z') outranks the cycle a frame came out
    of, and the two would not fit on one chip anyway."""
    return _STAMP is not None


def note_source(label):
    """Record one dataset this figure is drawn from ('METAR', 'NDBC BUOY',
    'GOES-19 CH9 WV', 'WPC FRONTS', 'HRRR RUN 12Z').

    Order is fetch order, which is also reading order: the model that carries
    the field comes first, the obs and analyses that refine it follow. The chip
    lists each source ONCE no matter how many layers came from it."""
    if not label:
        return
    text = ' '.join(str(label).split()).upper()
    if not text:
        return
    if text not in _SOURCES:
        _SOURCES.append(text)
    _SOURCE_USES[text] = _SOURCE_USES.get(text, 0) + 1


def drop_source(label):
    """Un-register a source whose fetch failed after it was noted. The chip has
    to be honest about the tier that actually drew: a THREDDS dataset resolves
    (and registers) before its NCSS query runs, and that query can still come
    back empty.

    Reference-counted, because one run legitimately backs several layers — the
    thickness chart pulls RAP heights AND a RAP precip rate. If the precip pull
    alone dies, RAP still drew the chart and must stay on the chip; only the
    LAST claim on a label takes it off."""
    if not label:
        return
    text = ' '.join(str(label).split()).upper()
    for i, s in enumerate(_SOURCES):
        if s == text or s.startswith(text + ' '):
            n = _SOURCE_USES.get(s, 1) - 1
            if n > 0:
                _SOURCE_USES[s] = n
            else:
                _SOURCE_USES.pop(s, None)
                del _SOURCES[i]
            return


def note_model_dataset(url, ds_name=None, cycle=None):
    """Record the model run behind this figure, from a THREDDS dataset name
    ('RAP_CONUS_13km_20260728_2100.grib2') or an explicit cycle datetime.
    Returns the label it registered (or None), so a caller can drop_source() it
    if the fetch it opened goes on to fail.

    EVERY tier registers, in fetch order. A tiered blend (HRRR>RAP>GFS) really
    is drawn from all three, and the chip now says so instead of naming only
    whichever one happened to be pulled first."""
    # Model name from the catalog PATH (.../grib/NCEP/RAP/CONUS_13km/...) — the
    # anchor is '/NCEP/', not 'grib', or every stamp reads 'NCEP'. The dataset
    # NAME is only the fallback: UCAR files RAP under its internal 'RR' prefix
    # ('RR_CONUS_13km_20260728_2000.grib2'), hence the alias map.
    model, hh = None, None
    m = re.search(r'/NCEP/([A-Za-z0-9\-]+)/', str(url) or '')
    if m:
        model = m.group(1).upper()
    if ds_name:
        d = re.search(r'_(\d{8})_(\d{2})(\d{2})', str(ds_name))
        if d:
            hh = d.group(2)
        if not model:
            n = re.match(r'([A-Za-z0-9]+)', str(ds_name))
            model = {'RR': 'RAP'}.get((n.group(1).upper() if n else ''),
                                      n.group(1).upper() if n else None)
    model = model or 'MODEL'
    if hh is None and cycle is not None:
        hh = f"{cycle.hour:02d}"
    if hh is None:
        return None
    label = f"{model} RUN {hh}Z"
    note_source(label)
    return label


def take_stamp():
    """Consume the pending chip text: the explicit stamp first (it names the
    issuing center's own time), then every source noted, ' · ' separated.
    Clears everything so nothing leaks to the next figure.

    A source is dropped when the explicit stamp already speaks for it —
    forecast_maps stamps 'GFS INIT 06Z' over the auto-captured 'GFS RUN 06Z',
    and the chip should not carry both."""
    global _STAMP, _SOURCES, _SOURCE_USES
    parts = []
    if _STAMP:
        parts.append(_STAMP.upper())
    head = parts[0] if parts else ''
    for s in _SOURCES:
        tok = s.split(' ', 1)[0]
        if head and (s == head or tok in head.split()):
            continue
        parts.append(s)
    _STAMP = None
    _SOURCES = []
    _SOURCE_USES = {}
    return ' · '.join(parts) or None


# Installed at import, which is the only place that reaches every engine: they
# all import this module to get their header, and the ones that do not have no
# header to twin. A no-op under FB_BOTH_LOOKS=0 and during an in-app capture
# (both_looks() is False while LITE is on), so the interactive renderer and the
# GUI's own figures are untouched.
if _BOTH:
    install_dual_save()
