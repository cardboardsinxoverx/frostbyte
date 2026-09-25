#!/usr/bin/env python3
"""Build GUIDES/skewt_guide.pdf — "Reading the Skew-T", the field guide to the
upper-air sounding product.

The guide is a 20-page landscape-letter ReportLab document whose screenshots
are cropped out of ONE full-resolution skewt.py render, so refreshing the
guide is:

    ./.venv-1/bin/python skewt.py FFC analysis
    ./.venv-1/bin/python skewt.py FFC 00Z        # banner strip, Observed mode
    ./.venv-1/bin/python skewt.py FFC NAM 18     # banner strip, Forecast mode
    ./.venv-1/bin/python make_skewt_guide.py [path/to/skewt_*.png]

With no argument the newest PNG under output/skewt/ is used; the Observed and
Forecast renders (matched by filename in the same directory) contribute only
their banner strips to the mode-comparison page and are optional.  Crop boxes and
the at-a-glance callout positions are fractions of the source image, so a new
render with the same layout needs no retuning.  --crops-only writes the crop
PNGs to guide_build/ and stops, which is how you sanity-check the boxes after
a layout change in skewt.py.

All prose is American English (see the axis-label/GUI convention: color,
center, organize, favorable, behavior).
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

import glob
import os
import sys

from PIL import Image as PILImage, ImageDraw, ImageFont

from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.platypus import (BaseDocTemplate, Frame, Image, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer,
                                Table, TableStyle)

ROOT = _fb_sources.ROOT
OUT_PDF = os.path.join(ROOT, "GUIDES", "skewt_guide.pdf")
BUILD = os.path.join(ROOT, "GUIDES", ".skewt_guide_build")

PAGE_W, PAGE_H = landscape(letter)          # 792 x 612 pt
MARGIN = 0.55 * inch

# ---------------------------------------------------------------- palette --
NAVY = HexColor("#0d2233")      # header band / cover
TEAL = HexColor("#1580a0")      # accents, section heads
TITLE = HexColor("#12293d")     # page titles
INK = HexColor("#222a30")       # body text
MUTED = HexColor("#6b7a85")     # captions, footer
ALT = HexColor("#eff3f6")       # alternating table rows
GRID = HexColor("#d5dde2")      # table grid lines
WARN = HexColor("#b03a2e")      # red advisory text
CYAN = HexColor("#39c2e8")      # cover subtitle / badge fill

# ------------------------------------------------------------------ crops --
# Fractions (x0, y0, x1, y1) of the source render.  Tuned against the
# banner-theme layout (reframe_to_content + draw_banner_flush).
CROPS = {
    "glance":      (0.000, 0.000, 1.000, 1.000),   # gets numbered badges
    "skewt_full":  (0.000, 0.150, 0.468, 0.820),
    "skewt_upper": (0.000, 0.150, 0.468, 0.575),
    "skewt_lower": (0.000, 0.455, 0.468, 0.816),
    "wind_cols":   (0.462, 0.150, 0.556, 0.815),
    "hodograph":   (0.556, 0.150, 1.000, 0.808),
    "kinematics":  (0.742, 0.190, 0.955, 0.380),
    "parcel_tbl":  (0.575, 0.810, 0.988, 0.878),
    "index_tbls":  (0.575, 0.878, 0.988, 0.985),
    "diag_panels": (0.010, 0.822, 0.408, 0.995),
    "chips":       (0.4085, 0.810, 0.573, 0.868),
    "sars":        (0.415, 0.862, 0.572, 0.992),
}

# element number -> fractional (x, y) badge center on the full render
GLANCE_BADGES = {
    1:  (0.750, 0.105),   # broadcast banner / run stamp
    2:  (0.075, 0.375),   # skew-T log-p diagram
    3:  (0.4925, 0.520),  # wind column
    4:  (0.5325, 0.520),  # temp adv column
    5:  (0.780, 0.615),   # hodograph
    6:  (0.722, 0.235),   # kinematics table
    7:  (0.9825, 0.490),  # height color bar
    8:  (0.308, 0.207),   # lapse-rate inset
    9:  (0.095, 0.777),   # effective inflow bar
    10: (0.080, 0.588),   # 700-500 bracket
    11: (0.790, 0.838),   # parcel table
    12: (0.790, 0.928),   # index tables
    13: (0.060, 0.908),   # sig tor panel
    14: (0.158, 0.908),   # SR wind vs height
    15: (0.250, 0.908),   # storm slinky
    16: (0.360, 0.908),   # theta-e
    17: (0.437, 0.822),   # precip chip
    18: (0.437, 0.850),   # storm hazard chip
    19: (0.493, 0.925),   # SARS box
}

BADGE_FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf",
]


def newest_render():
    hits = sorted(glob.glob(os.path.join(ROOT, "output", "skewt", "*", "skewt_*.png")),
                  key=os.path.getmtime)
    if not hits:
        sys.exit("No skewt render found under output/skewt/ — run skewt.py first.")
    analysis = [h for h in hits if "Analysis" in os.path.basename(h)]
    return (analysis or hits)[-1]


# The mode-banner strips on the "Getting the sounding" page come from one
# render per mode, matched by filename in the main render's directory.
BANNER_BAND = (0.088, 0.063, 1.0, 0.131)   # second banner row: title + stamp chip


def mode_renders(src_dir):
    all_pngs = sorted(glob.glob(os.path.join(src_dir, "skewt_*.png")),
                      key=os.path.getmtime)
    modes = {}
    for p in all_pngs:                       # newest of each mode wins
        base = os.path.basename(p)
        if "Analysis" in base:
            modes["banner_analysis"] = p
        elif "Forecast" in base:
            modes["banner_forecast"] = p
        else:
            modes["banner_observed"] = p
    return modes


MAX_CROP_PX = 2200      # embedded-image width cap; ~300 dpi at print size


def save_capped(img, path, cap=MAX_CROP_PX):
    """Cap width and save as high-quality JPEG (dark UI screenshots compress
    ~5x better than PNG with no visible loss at print resolution)."""
    if img.width > cap:
        img = img.resize((cap, round(img.height * cap / img.width)),
                         PILImage.LANCZOS)
    img.save(path, quality=90)


def make_crops(src):
    os.makedirs(BUILD, exist_ok=True)
    im = PILImage.open(src).convert("RGB")
    W, H = im.size
    paths = {}
    for name, (x0, y0, x1, y1) in CROPS.items():
        crop = im.crop((int(x0 * W), int(y0 * H), int(x1 * W), int(y1 * H)))
        p = os.path.join(BUILD, f"{name}.jpg")
        save_capped(crop, p)
        paths[name] = p

    # at-a-glance: badge the full render
    glance = im.copy()
    draw = ImageDraw.Draw(glance)
    r = int(W * 0.011)
    font = None
    for f in BADGE_FONTS:
        if os.path.exists(f):
            font = ImageFont.truetype(f, int(r * 1.35))
            break
    for num, (fx, fy) in GLANCE_BADGES.items():
        cx, cy = fx * W, fy * H
        draw.ellipse([cx - r, cy - r, cx + r, cy + r],
                     fill=(57, 194, 232), outline=(10, 30, 45), width=max(2, r // 8))
        text = str(num)
        if font:
            tw = draw.textlength(text, font=font)
            draw.text((cx - tw / 2, cy - r * 0.78), text, fill=(10, 30, 45), font=font)
    p = os.path.join(BUILD, "glance.jpg")
    save_capped(glance, p, cap=3200)
    paths["glance"] = p

    for name, mode_src in mode_renders(os.path.dirname(src)).items():
        mim = PILImage.open(mode_src).convert("RGB")
        mw, mh = mim.size
        x0, y0, x1, y1 = BANNER_BAND
        strip = mim.crop((int(x0 * mw), int(y0 * mh), int(x1 * mw), int(y1 * mh)))
        sp = os.path.join(BUILD, f"{name}.jpg")
        save_capped(strip, sp)
        paths[name] = sp
    return paths, (W, H)


# ------------------------------------------------------------------ styles --
def S(name, **kw):
    base = dict(fontName="Helvetica", fontSize=8.5, leading=11.5, textColor=INK,
                alignment=TA_LEFT, spaceAfter=0)
    base.update(kw)
    return ParagraphStyle(name, **base)


ST = {
    "h1": S("h1", fontName="Helvetica-Bold", fontSize=21, leading=24, textColor=TITLE),
    "sub": S("sub", fontName="Helvetica-Oblique", fontSize=9.5, leading=12,
             textColor=MUTED, spaceAfter=8),
    "h2": S("h2", fontName="Helvetica-Bold", fontSize=11.5, leading=14,
            textColor=TEAL, spaceBefore=8, spaceAfter=4),
    "body": S("body"),
    "bullet": S("bullet", leftIndent=10, firstLineIndent=0, bulletIndent=2,
                spaceAfter=2.5),
    "th": S("th", fontName="Helvetica-Bold", fontSize=8, leading=10, textColor=white),
    "td": S("td", fontSize=8, leading=10.5),
    "cap": S("cap", fontName="Helvetica-Oblique", fontSize=7.8, leading=9.5,
             textColor=MUTED, alignment=1),
    "warn": S("warn", fontSize=8.2, leading=10.5, textColor=WARN, leftIndent=4,
              spaceBefore=3),
    "cov_t": S("cov_t", fontName="Helvetica-Bold", fontSize=40, leading=44,
               textColor=white),
    "cov_s": S("cov_s", fontSize=15, leading=19, textColor=CYAN),
    "cov_b": S("cov_b", fontSize=9, leading=13, textColor=HexColor("#9fb3c0")),
}


def P(text, style="body"):
    return Paragraph(text, ST[style])


def B(text):
    return Paragraph(text, ST["bullet"], bulletText="•")


def TD(text, bold=False, color=None, mono=False):
    s = ST["td"]
    if bold or color or mono:
        s = ParagraphStyle("tdx", parent=ST["td"],
                           fontName=("Courier" if mono else
                                     "Helvetica-Bold" if bold else "Helvetica"),
                           textColor=color or INK)
    return Paragraph(text, s)


def TH(text):
    return Paragraph(text, ST["th"])


def table(headers, rows, widths, style_extra=()):
    if headers is None:
        data = rows
        st = [("ROWBACKGROUNDS", (0, 0), (-1, -1), [white, ALT])]
        repeat = 0
    else:
        data = [[TH(h) for h in headers]] + rows
        st = [("BACKGROUND", (0, 0), (-1, 0), NAVY),
              ("ROWBACKGROUNDS", (0, 1), (-1, -1), [white, ALT])]
        repeat = 1
    st += [
        ("GRID", (0, 0), (-1, -1), 0.4, GRID),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ] + list(style_extra)
    return Table(data, colWidths=widths, style=TableStyle(st), repeatRows=repeat)


def two_col(left, right, gap=14, lw=None, rw=None):
    avail = PAGE_W - 2 * MARGIN - gap
    lw = lw or avail / 2
    rw = rw or avail - lw
    t = Table([[left, right]], colWidths=[lw, gap + rw],
              style=TableStyle([
                  ("VALIGN", (0, 0), (-1, -1), "TOP"),
                  ("LEFTPADDING", (0, 0), (-1, -1), 0),
                  ("RIGHTPADDING", (0, 0), (0, 0), gap),
                  ("RIGHTPADDING", (1, 0), (1, 0), 0),
                  ("TOPPADDING", (0, 0), (-1, -1), 0),
                  ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
              ]))
    return t


def fit_image(path, max_w, max_h):
    with PILImage.open(path) as im:
        w, h = im.size
    scale = min(max_w / w, max_h / h)
    return Image(path, width=w * scale, height=h * scale)


# ------------------------------------------------------- page furniture --
SECTIONS = {}


def on_page(canv, doc):
    page = canv.getPageNumber()
    if page == 1:
        return
    canv.saveState()
    canv.setFillColor(NAVY)
    canv.rect(0, PAGE_H - 30, PAGE_W, 30, stroke=0, fill=1)
    canv.setFillColor(TEAL)
    canv.rect(0, PAGE_H - 33, PAGE_W, 3, stroke=0, fill=1)
    canv.setFillColor(white)
    canv.setFont("Helvetica-Bold", 8.5)
    canv.drawString(MARGIN, PAGE_H - 19.5, "FROSTBYTE  ·  SKEW-T FIELD GUIDE")
    canv.setFillColor(CYAN)
    canv.setFont("Helvetica", 8.5)
    canv.drawRightString(PAGE_W - MARGIN, PAGE_H - 19.5, SECTIONS.get(page, ""))
    canv.setStrokeColor(GRID)
    canv.line(MARGIN, 26, PAGE_W - MARGIN, 26)
    canv.setFillColor(MUTED)
    canv.setFont("Helvetica", 7.5)
    canv.drawString(MARGIN, 16, "Generated from skewt.py — FrostByte · © 2026 Evan J. Lane")
    canv.drawRightString(PAGE_W - MARGIN, 16, str(page))
    canv.restoreState()


def on_cover(canv, doc):
    canv.saveState()
    canv.setFillColor(NAVY)
    canv.rect(0, 0, PAGE_W, PAGE_H, stroke=0, fill=1)
    canv.setFillColor(TEAL)
    canv.rect(0, PAGE_H - 14, PAGE_W, 14, stroke=0, fill=1)
    canv.setStrokeColor(HexColor("#1c3a52"))
    canv.setLineWidth(0.7)
    for x in range(-int(PAGE_H), int(PAGE_W), 130):   # skewed "isotherms"
        canv.line(x, 0, x + PAGE_H * 0.55, PAGE_H)
    canv.restoreState()


# ------------------------------------------------------------------ build --
def build(img_paths):
    doc = BaseDocTemplate(OUT_PDF, pagesize=landscape(letter),
                          leftMargin=MARGIN, rightMargin=MARGIN,
                          topMargin=46, bottomMargin=32,
                          title="Reading the Skew-T — FrostByte Field Guide",
                          author="FrostByte",
                          subject="Skew-T sounding product reference")
    body_frame = Frame(MARGIN, 32, PAGE_W - 2 * MARGIN, PAGE_H - 46 - 32, id="body")
    cover_frame = Frame(MARGIN + 18, 60, PAGE_W - 2 * MARGIN - 36, PAGE_H - 120,
                        id="cover")
    doc.addPageTemplates([
        PageTemplate(id="cover", frames=[cover_frame], onPage=on_cover),
        PageTemplate(id="page", frames=[body_frame], onPage=on_page),
    ])

    avail_w = PAGE_W - 2 * MARGIN
    story = []
    section_titles = []

    def start_page(section):
        section_titles.append(section)
        story.append(PageBreak())

    # ---- 1 · cover -------------------------------------------------------
    story.append(NextPageTemplate("page"))
    story.append(Spacer(1, 150))
    story.append(P("Reading the Skew-T", "cov_t"))
    story.append(P("A field guide to the FrostByte upper-air sounding product", "cov_s"))
    story.append(Spacer(1, 26))
    story.append(P("Every panel, marker, color and number on the chart — "
                   "what it is, what it means, and the order to read them in.", "cov_b"))
    story.append(Spacer(1, 8))
    story.append(P("Sample sounding: FFC (Peachtree City, GA) · HRRR Analysis 0-hr · "
                   "2026-07-30 08Z", "cov_b"))

    # ---- 2 · at a glance -------------------------------------------------
    start_page("At a glance")
    story.append(P("The chart at a glance", "h1"))
    story.append(P("Nineteen numbered elements. The index overleaf names each one "
                   "and points to the page that covers it.", "sub"))
    story.append(fit_image(img_paths["glance"], avail_w, 400))

    # ---- 3 · panel index -------------------------------------------------
    start_page("Panel index")
    story.append(P("Panel index", "h1"))
    story.append(P("Every element on the chart, in the order numbered opposite.", "sub"))
    idx = [
        ("1", "Banner", "Location, product, run stamp and product mode", "4"),
        ("2", "Skew-T log-p diagram", "Traces, parcels, CAPE/CIN, level markers", "5–8"),
        ("3", "Wind column", "Speed vs pressure, colored by height; barbs at the edge", "9"),
        ("4", "Temp Adv column", "Temperature advection through the column, °C/hr", "9"),
        ("5", "Hodograph", "Wind vectors 0–12 km, storm motions, effective SRH", "10"),
        ("6", "Kinematics table", "SRH, shear, mean wind and storm-relative wind by layer", "11"),
        ("7", "Height color bar", "Meters MSL — keys both the hodograph and the wind column", "10"),
        ("8", "Lapse-rate inset", "Four lapse rates in °C/km", "8"),
        ("9", "Effective inflow bar", "Purple I-bar: EIL base and top AGL, and effective SRH", "8"),
        ("10", "700–500 hPa bracket", "Mid-level lapse rate, drawn in place on the diagram", "8"),
    ]
    idx2 = [
        ("11", "Parcel table", "SB / ML / MU parcels: CAPE, CIN, LCL, LFC, EL, MPL, LI", "12"),
        ("12", "Index tables", "Thermodynamics, kinematics, composites and levels", "13–15"),
        ("13", "Sig Tornado Parameter", "A single bar with the 1.0 significance line", "16"),
        ("14", "SR Wind vs Height", "Storm-relative wind in three layers", "16"),
        ("15", "Storm Slinky", "Updraft trajectory proxy released at the LFC", "16"),
        ("16", "Theta-e profile", "Potential instability and the mid-level minimum", "16"),
        ("17", "Precip type chip", "Thermodynamic precip type, confidence and reason", "17"),
        ("18", "Storm hazard chip", "One severe-mode label from a threshold ladder", "17"),
        ("19", "SARS analogs", "Historical sounding matches and analog probabilities", "18"),
    ]
    half = (avail_w - 14) / 2
    wids = [0.07 * half, 0.33 * half, 0.50 * half, 0.10 * half]

    def idx_rows(entries):
        return [[TD(n), TD(e, bold=True), TD(w), TD(pg)] for n, e, w, pg in entries]

    story.append(two_col(
        table(["#", "Element", "What it is", "Page"], idx_rows(idx), wids),
        table(["#", "Element", "What it is", "Page"], idx_rows(idx2), wids)))
    story.append(Spacer(1, 10))
    story.append(P("The sample sounding used throughout this guide is <b>FFC "
                   "(Peachtree City, Georgia), HRRR Analysis 0-hr, 2026-07-30 08Z</b> — a "
                   "moist, lightly sheared mid-summer overnight profile. It is "
                   "deliberately unremarkable: every panel is populated, and nothing "
                   "is so extreme that it distracts from learning the layout."))

    # ---- 4 · getting the sounding ---------------------------------------
    start_page("Getting the sounding")
    story.append(P("Getting the sounding", "h1"))
    story.append(P("Three modes. Pick the one that answers your question — they "
                   "are not interchangeable, and they will disagree.", "sub"))
    w = avail_w
    story.append(table(
        ["Mode", "What it plots", "You supply", "Best for", "Watch out for"],
        [[TD("<b>Analysis</b><br/><font size=6.5 color=#6b7a85>(the default)</font>"),
          TD("Forecast hour 0 of the freshest run at the nearest BUFKIT site."),
          TD("ICAO; optionally a model"),
          TD("“What is the atmosphere doing right now” at any airport, "
             "not just launch sites."),
          TD("It is a model, not a measurement. It walks HRRR → RAP → NAMM "
             "→ NAM → GFS and the three nearest sites within 250 km — "
             "confirm the site in the title.")],
         [TD("<b>Observed</b>"),
          TD("The most recent radiosonde at a launch site."),
          TD("ICAO + cycle (00 / 06 / 12 / 18Z)"),
          TD("Ground truth. Verification, winter profiles, anything where shallow "
             "layers matter."),
          TD("Roughly 70 US launch sites. The profile can be up to 12 hours old.")],
         [TD("<b>Forecast</b>"),
          TD("A BUFKIT model sounding at a chosen forecast hour."),
          TD("ICAO + model + forecast hour"),
          TD("Timing convective initiation, inversions, precip-type transitions."),
          TD("Inherits every bias of the parent model. RAP/HRRR carry hourly "
             "output; GFS, NAM and NAMM run 6-hourly.")]],
        [w * 0.10, w * 0.20, w * 0.12, w * 0.245, w * 0.335]))
    story.append(P("Where the data comes from", "h2"))
    story.append(table(
        ["Mode", "Source chain (first success wins)"],
        [[TD("Observed"),
          TD("SPC tabular feed → IEM live JSON → University of Wyoming (the "
             "only international source) → legacy IEM wrapper (US only)")],
         [TD("Analysis / Forecast"),
          TD("BUFKIT files from the model mirrors. Available models: <b>GFS</b>, "
             "<b>HRRR</b>, <b>NAM</b>, <b>NAMM</b> (the NAM 4 km nest) and <b>RAP</b>.")]],
        [w * 0.16, w * 0.84]))
    story.append(P("Running it", "h2"))
    story.append(B("In the GUI: the <b>Aviation</b> panel, <b>Skew-T</b> row — mode, "
                   "ICAO (or the <b>Map</b> picker), cycle, model, forecast hour, then "
                   "<b>Plot</b>. The cycle, model and forecast-hour fields enable "
                   "themselves according to the mode."))
    story.append(B("The map picker shows the radiosonde network for <b>Observed</b>, and "
                   "adds every BUFKIT model site for <b>Analysis</b> and <b>Forecast</b>."))
    story.append(B("Bare three-letter US codes are padded to ICAO automatically (OAX "
                   "→ KOAX). Four-letter codes are passed through unchanged, so "
                   "international IDs work."))
    story.append(P("Reading the title bar — it tells you which mode you got", "h2"))
    story.append(table(
        ["Mode", "Title above the diagram", "Stamp on the banner", "Read it as"],
        [[TD("Analysis"),
          TD("FFC HRRR Analysis 0-hr (2026-07-30 08Z)", mono=True),
          TD("HRRR ANALYSIS 08Z", mono=True),
          TD("The site is the one actually used — which may not be the one you "
             "typed. The model is whichever of the five had data first. Valid time "
             "and run time are the same, because hour 0 <i>is</i> the run.")],
         [TD("Observed"),
          TD("FFC - 2026-07-30 00Z", mono=True),
          TD("OBS 00Z", mono=True),
          TD("No model name anywhere. That absence is how you know you are looking "
             "at a radiosonde.")],
         [TD("Forecast"),
          TD("FFC NAM Forecast 18-hr (2026-07-31 00Z)", mono=True),
          TD("NAM RUN 06Z", mono=True),
          TD("The bracketed time is the <i>valid</i> time; the run time is the valid "
             "time minus the forecast hour.")]],
        [w * 0.09, w * 0.265, w * 0.155, w * 0.49]))
    for strip in ("banner_analysis", "banner_observed", "banner_forecast"):
        if strip in img_paths:
            story.append(Spacer(1, 2))
            story.append(fit_image(img_paths[strip], avail_w * 0.60, 24))
    story.append(P("If the site code in the title is not the one you asked for, you are "
                   "in Analysis mode and it substituted the nearest BUFKIT site. That is "
                   "normal, but the profile now describes somewhere up to 250 km away "
                   "— which matters a great deal near a front, a coastline or "
                   "terrain.", "warn"))

    # ---- 5 · the grid ----------------------------------------------------
    start_page("The grid")
    story.append(P("The grid", "h1"))
    story.append(P("Before any of the data: what the background of the diagram is "
                   "telling you.", "sub"))
    story.append(table(
        ["Line", "What it is", "How you use it"],
        [[TD("Brown dash-dot", bold=True, color=HexColor("#9a5b1f")),
          TD("Dry adiabats"),
          TD("The path of an unsaturated parcel, cooling at 9.8 °C/km. A "
             "temperature trace parallel to these is a well-mixed layer.")],
         [TD("Purple dash-dot", bold=True, color=HexColor("#7d4bbd")),
          TD("Moist adiabats"),
          TD("The path of a saturated parcel. Parcels follow these above the LCL "
             "— which is why the parcel traces bend left there.")],
         [TD("Green long-dash", bold=True, color=HexColor("#2c8a3d")),
          TD("Mixing-ratio lines (labeled 1, 2, 4, 8, 16 g/kg)"),
          TD("Read moisture content directly: the value where the <i>dewpoint</i> "
             "trace sits is the actual mixing ratio; where the <i>temperature</i> "
             "trace sits is the saturation value.")],
         [TD("Cyan dashed", bold=True, color=HexColor("#1a9bbd")),
          TD("The 0 °C isotherm"),
          TD("Everything to its left is sub-freezing. The anchor for every winter "
             "question.")],
         [TD("Teal diagonal bands"),
          TD("10 °C-wide reading stripes, every 20 °C"),
          TD("Purely a visual aid — they keep your eye tracking the same skewed "
             "isotherm across the diagram.")],
         [TD("White horizontals"),
          TD("Labeled pressure levels"),
          TD("1000, 850, 700, 500, 400, 300, 200 and 100 hPa.")]],
        [w * 0.145, w * 0.235, w * 0.62]))
    story.append(P("Axes", "h2"))
    story.append(B("<b>Vertical:</b> pressure on a logarithmic scale, 1000 hPa at the "
                   "bottom to 100 hPa at the top. Log spacing means equal vertical "
                   "distance is roughly equal <i>height</i>, not equal pressure."))
    story.append(B("<b>Horizontal:</b> temperature, –40 to +60 °C — but "
                   "the isotherms are rotated 45° to the right. That rotation is "
                   "the “skew”."))
    story.append(B("<b>Why skew it:</b> it pulls the temperature and dewpoint traces "
                   "apart so the moisture gap is readable, and it makes a dry-adiabatic "
                   "layer stand up near-vertically instead of leaning — which is "
                   "what lets you judge stability by eye."))
    story.append(Spacer(1, 4))
    story.append(fit_image(img_paths["skewt_lower"], avail_w * 0.62, 200))
    story.append(Spacer(1, 2))
    story.append(P("The lower half of the diagram. Mixing-ratio labels along the "
                   "bottom, the cyan 0 °C isotherm running up to the right, and "
                   "the LCL and CCL marked on the traces.", "cap"))

    # ---- 6 · four traces -------------------------------------------------
    start_page("The four traces")
    story.append(P("The four traces", "h1"))
    story.append(P("What the atmosphere actually measured or forecast — before "
                   "any parcel is lifted.", "sub"))
    lw = avail_w * 0.42
    trace_tbl = table(
        ["Trace", "Meaning"],
        [[TD("Red solid<br/>Temperature", bold=True, color=HexColor("#c22")),
          TD("The environmental temperature profile.")],
         [TD("Green solid<br/>Dewpoint", bold=True, color=HexColor("#2c8a3d")),
          TD("The moisture profile.")],
         [TD("Blue dashed<br/>Wet bulb", bold=True, color=HexColor("#2b6bd8")),
          TD("The temperature air would reach if evaporation cooled it to "
             "saturation. The one that governs melting.")]],
        [lw * 0.30, lw * 0.70])
    right = [P("Reading them", "h2"),
             B("<b>The gap between red and green is the dewpoint depression.</b> "
               "Where they touch, the layer is saturated — that is cloud."),
             B("A long stretch where the two run together gives you a <b>cloud "
               "layer</b>: base where they converge, top where they split."),
             B("The red trace bending <i>right</i> with height is an <b>inversion</b>. "
               "Surface-based at dawn, subsidence aloft, or the base of an elevated "
               "mixed layer."),
             B("A near-dry-adiabatic red trace between roughly 700 and 500 hPa with a "
               "dry green trace beside it is an <b>elevated mixed layer</b> — the "
               "cap-plus-steep-lapse-rate combination that builds large hail."),
             B("Sharp notches left in the green trace are <b>dry intrusions</b>. A "
               "deep dry layer sitting on a moist boundary layer is the downburst "
               "signature — confirm it on the theta-e panel."),
             B("In winter, read the <b>blue</b> trace. Evaporative cooling can drop a "
               "wet-bulb below freezing while the temperature is still above it, and "
               "precipitation follows the wet bulb.")]
    story.append(two_col(trace_tbl, right, lw=lw))
    story.append(Spacer(1, 6))
    story.append(fit_image(img_paths["skewt_upper"], avail_w * 0.60, 180))
    story.append(Spacer(1, 2))
    story.append(P("Upper half. Note how far the green dewpoint trace runs to the left "
                   "of the red temperature trace through the mid-levels — a deep "
                   "dry layer aloft.", "cap"))

    # ---- 7 · parcels -----------------------------------------------------
    start_page("Parcels, CAPE and CIN")
    story.append(P("Parcels, CAPE and CIN", "h1"))
    story.append(P("Four lifted parcels are drawn. Which one is relevant depends on "
                   "where the storm is rooted.", "sub"))
    story.append(table(
        ["Trace", "Parcel", "Lifted from"],
        [[TD("White solid", bold=True), TD("SB — surface based"),
          TD("The surface observation.")],
         [TD("Magenta dashed", bold=True, color=HexColor("#c231b5")),
          TD("ML — mixed layer"), TD("The average of the lowest 100 hPa.")],
         [TD("Yellow dotted", bold=True, color=HexColor("#b8a11c")),
          TD("MU — most unstable"),
          TD("The level with the highest equivalent potential temperature in the "
             "lower troposphere.")],
         [TD("Orange dash-dot", bold=True, color=HexColor("#d07818")),
          TD("Downdraft"),
          TD("A parcel brought down dry-adiabatically — brackets the gust-front "
             "/ downburst temperature.")]],
        [w * 0.135, w * 0.185, w * 0.68]))
    story.append(Spacer(1, 6))
    img = fit_image(img_paths["skewt_full"], avail_w * 0.475, 268)
    right = [P("The shading", "h2"),
             B("<b>Red fill</b> — CAPE. The area where the lifted parcel is "
               "<i>warmer</i> than the environment. Its area is the energy available "
               "to the updraft."),
             B("<b>Blue fill</b> — CIN. The area where the parcel is <i>colder</i> "
               "and must be forced. This is the cap."),
             P("Choosing the parcel", "h2"),
             B("<b>Afternoon, well-mixed, storms rooted at the surface</b> → read "
               "the SB or ML row. ML is the more honest of the two on a hot day; SB "
               "can be inflated by a single warm surface observation."),
             B("<b>Nocturnal, elevated, or above a stable layer</b> → read MU. If "
               "MU CAPE is much larger than SB CAPE, the storms will be elevated, and "
               "surface-based tornado ingredients — LCL height, 0–1 km SRH "
               "— do not apply to them."),
             B("<b>Large CAPE with large CIN</b> is a loaded gun. Something has to "
               "break the cap: heating to the convective temperature, a front, "
               "terrain, or a shortwave. Check the Conv Temp against the Max Temp in "
               "the thermodynamics table."),
             B("The <b>downdraft</b> parcel is easy to ignore and shouldn't be — "
               "it is what sets the gust-front temperature and, with a dry mid-level "
               "layer, the wind threat.")]
    cap = P("The full Skew-T panel. White SB, magenta ML and yellow MU parcels all "
            "lift from near the surface here; the orange downdraft parcel descends "
            "to the right.", "cap")
    story.append(two_col([img, Spacer(1, 2), cap], right, lw=avail_w * 0.49))

    # ---- 8 · levels ------------------------------------------------------
    start_page("Levels and lapse rates")
    story.append(P("Levels, the inflow bar and the lapse rates", "h1"))
    story.append(P("The markers drawn on the diagram itself.", "sub"))
    story.append(table(
        ["Marker", "Level", "What it tells you"],
        [[TD("Orange dot"), TD("LCL — lifting condensation level"),
          TD("Cloud base. Low LCL with instability and low-level spin is "
             "tornado-friendly; a high LCL points to a wind and dry-microburst "
             "regime.")],
         [TD("Label"), TD("LFC — level of free convection"),
          TD("Where the parcel becomes buoyant. A large LCL-to-LFC gap means deep "
             "CIN to erode first.")],
         [TD("Label"), TD("EL — equilibrium level"),
          TD("Where the parcel stops being buoyant — effectively the anvil / "
             "storm top.")],
         [TD("Yellow dot"), TD("MPL — maximum parcel level"),
          TD("How far momentum carries the parcel above the EL. The overshooting "
             "top.")],
         [TD("Pink label"), TD("CCL — convective condensation level"),
          TD("The cloud base you get by heating the surface rather than forcing "
             "it. Pairs with the Conv Temp.")],
         [TD("Cyan dot"), TD("FL — freezing level"),
          TD("Hail melt depth in summer; the rain / snow anchor in winter.")],
         [TD("Purple I-bar<br/>(lower left)", bold=True, color=HexColor("#7d4bbd")),
          TD("Effective inflow layer"),
          TD("The layer that can actually feed an updraft — SHARPpy's test of "
             "at least 100 J/kg CAPE and no worse than –250 J/kg CIN. Labeled "
             "with base and top height AGL, and the effective SRH in m²/s² "
             "beside the top. A base reading <b>SFC</b> means boundary-layer air is "
             "being ingested — a prerequisite for surface-based tornadoes.")],
         [TD("Red bracket", bold=True, color=HexColor("#c22")),
          TD("700–500 hPa lapse rate"),
          TD("Drawn between those two levels with its value above the bracket, so "
             "you can see it in the context of the profile.")]],
        [w * 0.115, w * 0.20, w * 0.685]))
    story.append(P("The lapse-rate inset (top right of the diagram)", "h2"))
    story.append(table(
        ["Sfc–3 km AGL", "3–6 km AGL", "850–500 hPa", "700–500 hPa",
         "Reference"],
        [[TD("Boundary-layer mixing depth and low-level stability."),
          TD("Mid-level steepness — the updraft acceleration layer."),
          TD("The classic broad mid-level measure."),
          TD("The hail layer. The value repeated on the red bracket."),
          TD("9.8 °C/km is dry adiabatic. <b>≥ 8</b> is steep and "
             "hail-supportive; <b>6–7</b> is typical/moist; <b>&lt; 5.5</b> is "
             "stable.")]],
        [w * 0.16, w * 0.16, w * 0.155, w * 0.165, w * 0.36]))
    story.append(Spacer(1, 6))
    story.append(fit_image(img_paths["skewt_lower"], avail_w * 0.52, 168))
    story.append(Spacer(1, 2))
    story.append(P("Purple EIL bar at lower left with its base reading SFC — "
                   "boundary-layer air is being ingested — the red 700–500 "
                   "hPa bracket above it, and the LCL, CCL and LFC marked on the "
                   "traces.", "cap"))

    # ---- 9 · wind & advection columns -----------------------------------
    start_page("Wind and advection")
    story.append(P("The wind and temperature-advection columns", "h1"))
    story.append(P("Two narrow strips between the diagram and the hodograph, on the "
                   "same pressure scale.", "sub"))
    colw = avail_w * 0.40
    left = [P("Wind (kt)", "h2"),
            P("One horizontal bar per level, drawn from zero out to the wind speed "
              "in knots, <b>colored by height above sea level</b> using the same "
              "rainbow ramp as the hodograph and the color bar on the right of the "
              "page. Standard barbs run down the right edge (half barb 5 kt, full "
              "barb 10 kt, pennant 50 kt)."),
            Spacer(1, 4), P("<b>Use it to:</b>"),
            B("Find the nose of a low-level jet — a bulge in the bars near "
              "850–925 hPa."),
            B("See how deep the strong flow is, and whether it overlaps the "
              "storm-bearing layer."),
            B("Spot sharp speed changes that mean shear-driven turbulence.")]
    mid = [P("Temp Adv (°C/hr)", "h2"),
           P("Temperature advection through the column on a ±10 °C/hr "
             "axis, with a white zero line. <b><font color=#c0392b>Red fill = warm "
             "advection</font></b>; <b><font color=#2b6bd8>blue fill = cold "
             "advection</font></b>."),
           Spacer(1, 4), P("<b>Use it to:</b>"),
           B("Identify low-level warm advection — the isentropic-lift signature "
             "behind elevated storms and overrunning precipitation."),
           B("Spot mid-level cold advection, which steepens lapse rates and "
             "destabilizes the column with time."),
           B("Recognize the destabilizing couplet: warm advection below, cold "
             "advection above."),
           B("Infer the wind-profile change with height — veering winds give "
             "warm advection, backing winds give cold.")]
    img = fit_image(img_paths["wind_cols"], avail_w * 0.16, 330)
    t = Table([[left, mid, [img, Spacer(1, 2),
                            P("The wind and temperature-advection columns, full "
                              "depth.", "cap")]]],
              colWidths=[colw, colw, avail_w - 2 * colw],
              style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (0, 0), 0),
                                ("LEFTPADDING", (1, 0), (-1, -1), 14),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    story.append(t)

    # ---- 10 · hodograph --------------------------------------------------
    start_page("The hodograph")
    story.append(P("The hodograph", "h1"))
    story.append(P("The wind profile plotted as vectors instead of against pressure. "
                   "This is where storm mode is decided.", "sub"))
    lw = avail_w * 0.46
    left = [P("The trace connects the tips of the wind vectors from the surface up "
              "to 12 km, colored by height — read it against the color bar at "
              "the right edge of the page (meters MSL). Axes are u and v components "
              "in m/s, ±60."),
            Spacer(1, 4), P("Markers", "h2"),
            table(["Marker", "Meaning"],
                  [[TD("Blue circle", bold=True), TD("Surface wind")],
                   [TD("Cyan ×", bold=True), TD("6 km wind")],
                   [TD("Red open circle", bold=True),
                    TD("Bunkers right mover (RM) — the storm motion every SRH "
                       "value on this chart assumes")],
                   [TD("Blue filled circle", bold=True),
                    TD("Bunkers left mover (LM)")],
                   [TD("White square", bold=True), TD("0–6 km mean wind")],
                   [TD("Open circles", bold=True),
                    TD("Corfidi upshear / downshear vectors — MCS propagation, "
                       "training rainfall")],
                   [TD("Cyan dashed", bold=True), TD("0–3 km RM bounds")],
                   [TD("Purple shading", bold=True), TD("The effective SRH area")],
                   [TD("Corner insets", bold=True),
                    TD("Wind barbs at 1 and 6 km AGL (left) and 3 and 9 km AGL "
                       "(right)")]],
                  [lw * 0.30, lw * 0.70])]
    right = [P("Reading the shape", "h2"),
             B("<b>Short and straight</b> — weak, disorganized, pulse storms."),
             B("<b>Long and straight</b> — splitting storms with mirror-image "
               "left and right movers; bow echoes and a wind threat."),
             B("<b>Clockwise curve, especially in the lowest 1–3 km</b> — "
               "right-moving supercells favored. The <i>area swept between the trace "
               "and the RM marker is the SRH</i>, which is why a fat low-level loop "
               "matters more than raw speed."),
             B("<b>Large low-level curvature plus a long overall hodograph</b> — "
               "tornado potential. Cross-check the STP panel and the LCL height."),
             B("<b>Counter-clockwise curve</b> — left movers favored; typically "
               "a hail rather than tornado signal."),
             B("<b>RM marker sitting far off the trace</b> means strong "
               "storm-relative flow — good inflow, good ventilation of "
               "precipitation away from the updraft."),
             Paragraph("<b>Note:</b> the trace is plotted in m/s. Multiply by 1.94 "
                       "to compare against the knot-based thresholds most references "
                       "quote.", ST["warn"])]
    story.append(two_col(left, right, lw=lw))
    story.append(Spacer(1, 6))
    story.append(fit_image(img_paths["hodograph"], avail_w * 0.42, 150))
    story.append(Spacer(1, 2))
    story.append(P("A compact, kinked hodograph — light flow near the surface "
                   "with moderate northwest flow aloft. Storm motions, mean wind "
                   "and Corfidi vectors all sit close to the low-level trace.", "cap"))

    # ---- 11 · kinematics table ------------------------------------------
    start_page("Kinematics table")
    story.append(P("The kinematics table", "h1"))
    story.append(P("Floating in the top right of the hodograph. Layer-by-layer shear "
                   "and helicity.", "sub"))
    story.append(fit_image(img_paths["kinematics"], avail_w * 0.62, 165))
    story.append(Spacer(1, 8))
    lw = avail_w * 0.44
    left = [P("Columns", "h2"),
            table(None,
                  [[TD("SRH", bold=True),
                    TD("Storm-relative helicity, m²/s², computed against "
                       "Bunkers RM")],
                   [TD("Shear", bold=True),
                    TD("Bulk shear magnitude across the layer — printed in "
                       "<b>m/s</b>")],
                   [TD("MnWind", bold=True),
                    TD("Mean wind through the layer, direction/speed")],
                   [TD("SRW", bold=True),
                    TD("Storm-relative wind, direction/speed")]],
                  [lw * 0.22, lw * 0.78]),
            Spacer(1, 5),
            P("<b>Rows:</b> SFC–1 km, SFC–3 km, effective inflow layer, "
              "SFC–6 km, SFC–8 km, LCL–EL (the cloud-bearing layer) "
              "and effective shear (EBWD). The block beneath gives Bunkers RM and "
              "LM, the mean wind, both Corfidi vectors and the 6 km wind, all as "
              "direction/speed."),
            Spacer(1, 4),
            P("<b>“---” means not computable</b>, most often because no "
              "effective inflow layer exists. It does not mean zero.")]
    rw = avail_w - lw - 14
    right = [P("Operational reference", "h2"),
             table(["Quantity", "Marginal", "Supportive", "Strong"],
                   [[TD("0–1 km SRH (m²/s²)"), TD("&lt; 100"),
                     TD("100–200"), TD("&gt; 200 (&gt; 400 extreme)")],
                    [TD("0–3 km SRH"), TD("&lt; 150"), TD("150–300"),
                     TD("&gt; 300")],
                    [TD("Effective SRH"), TD("&lt; 100"), TD("100–250"),
                     TD("&gt; 250")],
                    [TD("0–6 km shear"), TD("&lt; 10 m/s<br/>(20 kt)"),
                     TD("10–20 m/s<br/>(20–39 kt)"),
                     TD("&gt; 20 m/s<br/>(&gt; 39 kt)")],
                    [TD("Eff. shear (EBWD)"), TD("&lt; 10 m/s"), TD("10–15 m/s"),
                     TD("&gt; 15 m/s (30 kt)")],
                    [TD("0–2 km SRW"), TD("&lt; 10 kt"), TD("10–15 kt"),
                     TD("&gt; 15 kt")],
                    [TD("Critical angle"), TD("—"), TD("—"),
                     TD("near 90° favors streamwise inflow")]],
                   [rw * 0.28, rw * 0.20, rw * 0.24, rw * 0.28])]
    story.append(two_col(left, right, lw=lw))
    story.append(P("Reference bands are operational rules of thumb, not values "
                   "computed by the product. Prefer the effective-layer rows whenever "
                   "the storm base is elevated.", "warn"))

    # ---- 12 · parcel table ----------------------------------------------
    start_page("Parcel table")
    story.append(P("The parcel table", "h1"))
    story.append(P("Three parcels × seven quantities. The core numbers of the "
                   "whole chart.", "sub"))
    story.append(fit_image(img_paths["parcel_tbl"], avail_w * 0.82, 110))
    story.append(Spacer(1, 8))
    lw = avail_w * 0.40
    left = [table(["Column", "Units", "Meaning"],
                  [[TD("CAPE"), TD("J/kg"),
                    TD("Convective available potential energy — updraft fuel")],
                   [TD("CIN"), TD("J/kg"),
                    TD("Convective inhibition — the cap, printed negative")],
                   [TD("LCL"), TD("m AGL"), TD("Cloud base")],
                   [TD("LFC"), TD("m AGL"), TD("Level of free convection")],
                   [TD("EL"), TD("m AGL"), TD("Equilibrium level / anvil")],
                   [TD("MPL"), TD("m AGL"), TD("Maximum parcel level / overshoot")],
                   [TD("LI"), TD("°C"),
                    TD("Lifted index — negative is unstable")]],
                  [lw * 0.18, lw * 0.16, lw * 0.66]),
            Spacer(1, 5),
            P("Rows are <b>SFC BASE</b> (surface parcel), <b>MIXED (100mb)</b> "
              "(lowest 100 hPa averaged) and <b>MOST UNSTBL</b>. A "
              "<b>“---”</b> means the value came back masked and could "
              "not be computed.")]
    rw = avail_w - lw - 14
    right = [P("Operational reference", "h2"),
             table(None,
                   [[TD("CAPE (J/kg)", bold=True),
                     TD("&lt; 500 weak · 500–1000 marginal · "
                        "1000–2500 moderate · 2500–4000 strong · "
                        "&gt; 4000 extreme")],
                    [TD("CIN (J/kg)", bold=True),
                     TD("0 to –25 negligible · –25 to –100 weak "
                        "cap · –100 to –200 strong cap · below "
                        "–200 likely capped")],
                    [TD("LCL (m AGL)", bold=True),
                     TD("&lt; 1000 tornado-favorable · 1000–1500 mixed "
                        "· &gt; 1500 high base, wind / dry-microburst regime")],
                    [TD("LI (°C)", bold=True),
                     TD("&gt; 0 stable · 0 to –3 marginal · –3 "
                        "to –6 moderate · below –6 strong")],
                    [TD("EL", bold=True),
                     TD("A high EL (&gt; 12 km) means deep, efficient convection; a "
                        "low EL caps storm intensity regardless of CAPE.")]],
                   [rw * 0.18, rw * 0.82]),
             Spacer(1, 5),
             P("In the sample above, the SB and MU rows are the <i>same</i> parcel "
               "— 531 J/kg rooted at the surface — behind –146 J/kg "
               "of CIN, with a much weaker 100-mb mixed parcel (60 J/kg). A "
               "<b>surface-based but capped</b> overnight profile: storms need the "
               "cap eroded before that CAPE is reachable.")]
    story.append(two_col(left, right, lw=lw))

    # ---- 13 · thermodynamics --------------------------------------------
    start_page("Thermodynamics")
    story.append(P("Index tables — Thermodynamics", "h1"))
    story.append(P("The left column of the three-part index block beneath the parcel "
                   "table.", "sub"))
    story.append(fit_image(img_paths["index_tbls"], avail_w * 0.86, 130))
    story.append(Spacer(1, 8))
    story.append(table(
        ["Field", "What it is", "Reference"],
        [[TD("PWAT"),
          TD("Precipitable water — the whole column's moisture, in inches."),
          TD("&lt; 0.75 dry · 1.0–1.5 moist · &gt; 1.75 heavy rain / "
             "flash flood · &gt; 2.0 tropical. Always judge against local "
             "climatology for the season.")],
         [TD("Surface RH"), TD("Relative humidity at the surface."),
          TD("Below 50% with meaningful CAPE is the inverted-V / dry-microburst "
             "regime. It is one of the three tests behind the <i>Strong Downburst "
             "Potential</i> hazard label.")],
         [TD("Sfc Wet Bulb"), TD("Surface wet-bulb temperature."),
          TD("The melting-controlling temperature, and the value this product's "
             "precip-type decision is built on. Watch it, not the surface "
             "temperature, in winter.")],
         [TD("Max Temp"),
          TD("Forecast maximum surface temperature from mixing out the morning "
             "inversion."),
          TD("Compare against Conv Temp.")],
         [TD("Conv Temp"),
          TD("The surface temperature needed to reach the CCL and initiate "
             "convection with no other forcing."),
          TD("If Max Temp reaches Conv Temp, expect storms to fire on heating "
             "alone. If it falls well short, you need a front, terrain or a "
             "shortwave.")],
         [TD("TT-INDEX"), TD("Total Totals."),
          TD("&gt; 44 thunderstorms possible · &gt; 50 severe possible · "
             "&gt; 55 significant severe")],
         [TD("K-INDEX"),
          TD("K Index, °C — weighted toward mid-level moisture."),
          TD("&lt; 20 none · 20–25 marginal · 26–30 moderate "
             "· 31–35 high · &gt; 35 very high. Best read as a "
             "heavy-rain indicator.")],
         [TD("Showalter"), TD("Showalter stability index, °C."),
          TD("&lt; +3 showers possible · +1 to –2 thunderstorms likely "
             "· –3 to –6 severe possible · below –6 "
             "extreme. Useful where the surface layer is unrepresentative.")]],
        [w * 0.115, w * 0.335, w * 0.55]))

    # ---- 14 · kinematics index ------------------------------------------
    start_page("Kinematics")
    story.append(P("Index tables — Kinematics", "h1"))
    story.append(P("The center column. Shear and helicity, condensed.", "sub"))
    story.append(table(
        ["Field", "What it is", "Reference"],
        [[TD("0–1 km SRH"),
          TD("Storm-relative helicity in the lowest kilometer, m²/s²."),
          TD("&lt; 100 marginal · 100–200 tornado-supportive · &gt; "
             "200 strong · &gt; 400 extreme. The single most useful low-level "
             "tornado ingredient here.")],
         [TD("0–3 km SRH"),
          TD("Helicity through the lower storm-bearing layer."),
          TD("&gt; 150 supercell-supportive · &gt; 300 strong")],
         [TD("0–6 km SRH"), TD("Deep-layer helicity."),
          TD("Context for the two above rather than a threshold in its own "
             "right.")],
         [TD("0–1 km SHEAR"), TD("Bulk shear magnitude, lowest kilometer."),
          TD("&gt; 7.5 m/s (15 kt) supports low-level organization.")],
         [TD("0–3 km SHEAR"), TD("Bulk shear, lowest 3 km."),
          TD("&gt; 10 m/s (20 kt) is meaningful for storm organization.")],
         [TD("0–6 km SHEAR"),
          TD("Deep-layer bulk shear — the standard storm-mode discriminator."),
          TD("&lt; 10 m/s (20 kt) multicell · 10–20 m/s (20–39 kt) "
             "organized / marginal supercell · &gt; 20 m/s (39 kt) supercell "
             "· &gt; 25 m/s strong")],
         [TD("850–500 Shear"),
          TD("Mid-level shear across the classic pressure layer."),
          TD("A useful MCS-organization and hail proxy, and less sensitive to a "
             "noisy surface wind than the surface-relative layers.")],
         [TD("Critical Angle"),
          TD("The angle between the 0–500 m shear vector and the "
             "storm-relative inflow."),
          TD("Near 90° means purely streamwise inflow — "
             "tornado-favorable. Shows <b>N/A</b> when no effective inflow layer "
             "exists. Purely kinematic; it says nothing about instability.")]],
        [w * 0.13, w * 0.30, w * 0.57]))
    story.append(P("<b>Units warning.</b> The SHEAR rows in this table print in "
                   "<b>meters per second</b>, while nearly every published threshold "
                   "— and the product's own storm-hazard logic — works in "
                   "<b>knots</b>. Multiply by 1.94: 10 m/s ≈ 19 kt, 15 m/s "
                   "≈ 29 kt, 20 m/s ≈ 39 kt, 25 m/s ≈ 49 kt. SRH is "
                   "in m²/s² and needs no conversion.", "warn"))

    # ---- 15 · composites -------------------------------------------------
    start_page("Composites and levels")
    story.append(P("Index tables — Composites and levels", "h1"))
    story.append(P("The right column. Ingredient-based parameters that bundle "
                   "several fields into one number.", "sub"))
    story.append(table(
        ["Field", "What it is", "Reference"],
        [[TD("EHI"),
          TD("Energy–Helicity Index — CAPE multiplied by SRH and scaled."),
          TD("&gt; 1 supercells and tornadoes possible · &gt; 2 significant "
             "tornado potential · &gt; 3 strong · &gt; 5 extreme")],
         [TD("BRN"),
          TD("Bulk Richardson Number — CAPE divided by a measure of shear."),
          TD("Roughly <b>10–50</b> is the supercell window. Much higher means "
             "shear is too weak for the available CAPE; much lower means shear will "
             "tear the updraft apart.")],
         [TD("SWEAT"),
          TD("Severe Weather Threat index — a legacy composite."),
          TD("&gt; 300 severe possible · &gt; 400 tornadoes possible. Dated, "
             "but a quick cross-check.")],
         [TD("SIG TORNADO"), TD("Significant Tornado Parameter (STP)."),
          TD("&gt; 1 is a significant-tornado (EF2+) environment · &gt; 4 "
             "high-end. Also drawn as the bar panel at the bottom left, with a red "
             "line at 1.0.")],
         [TD("SUPER COMP"), TD("Supercell Composite Parameter (SCP)."),
          TD("&gt; 1 supercell-supportive · &gt; 4 high-end. With MUCAPE "
             "≥ 1500 J/kg it is one of the two triggers for the <i>Significant "
             "Supercell / Large Hail</i> hazard label.")],
         [TD("SHIP"), TD("Significant Hail Parameter."),
          TD("&gt; 1 indicates an environment supporting 2-inch hail · &gt; "
             "1.5 higher-end. Printed to one decimal.")],
         [TD("CCL"), TD("Convective condensation level, in meters."),
          TD("The cloud base you would get by heating the surface to the Conv Temp "
             "rather than forcing ascent. Also labeled on the diagram in pink.")],
         [TD("FL"), TD("Freezing level, in meters."),
          TD("Hail melting depth in summer; the rain / snow line anchor in "
             "winter.")]],
        [w * 0.13, w * 0.33, w * 0.54]))
    story.append(Spacer(1, 4))
    story.append(P("Composites are shorthand, not verdicts. They were tuned on "
                   "Plains warm-season supercell environments and degrade over "
                   "terrain, in the cold season and in elevated-storm regimes. When "
                   "a composite disagrees with the ingredients, trust the "
                   "ingredients."))

    # ---- 16 · diagnostic panels -----------------------------------------
    start_page("Diagnostic panels")
    story.append(P("The four diagnostic panels", "h1"))
    story.append(P("Bottom left of the chart. Each answers one question the main "
                   "diagram cannot.", "sub"))
    story.append(fit_image(img_paths["diag_panels"], avail_w, 180))
    story.append(Spacer(1, 8))
    story.append(table(
        ["Panel", "What it shows", "How to read it"],
        [[TD("Significant Tornado Parameter"),
          TD("One blue bar on a 0–10 scale, with a red dashed line at 1.0 and "
             "the value printed above the bar."),
          TD("Above the red line is a significant-tornado environment. Shows "
             "<b>N/A</b> when the parameter cannot be computed — which is not "
             "the same as zero.")],
         [TD("Storm Relative Wind vs Height"),
          TD("Mean storm-relative wind, in knots, for three layers: <b><font "
             "color=#c0392b>Lower 0–2 km</font></b>, <b><font "
             "color=#b8a11c>Mid 4–6 km</font></b> and <b><font "
             "color=#1a9bbd>Upper 9–11 km</font></b>. A white dash-dot line "
             "marks 15 kt (severe) and a magenta line 50 kt (supercell)."),
          TD("The <b>upper</b> bar is the one people skip and shouldn't: weak "
             "anvil-level storm-relative flow dumps precipitation back into the "
             "updraft, giving HP and outflow-dominant storms. Strong upper SRW "
             "ventilates it away and keeps the updraft clean and tilted. The lower "
             "bar governs inflow strength.")],
         [TD("Storm Slinky"),
          TD("A parcel trajectory released at the LFC from (0,0), carried by the "
             "storm-relative wind, colored by height, with the Bunkers RM "
             "storm-motion vector, its speed and the updraft tilt annotated."),
          TD("Read the <b>shape</b>, not the coordinates. A tight corkscrew means "
             "a strongly rotating, upright updraft. A stretched, leaning trace "
             "means a tilted, sheared updraft that will struggle to organize. "
             "Qualitative by design.")],
         [TD("Theta-e vs Pressure"),
          TD("Equivalent potential temperature through the column, plotted against "
             "pressure."),
          TD("Theta-e <i>decreasing</i> with height is potential instability. The "
             "feature to hunt for is the <b>mid-level minimum</b>, typically "
             "600–700 hPa — the deeper it is, the more dry air is "
             "available for evaporative cooling and strong downdrafts. A surface "
             "theta-e ridge beneath a sharp mid-level minimum is the wet-microburst "
             "/ severe-wind signature.")]],
        [w * 0.16, w * 0.35, w * 0.49]))

    # ---- 17 · summary calls ---------------------------------------------
    start_page("Summary calls")
    story.append(P("The three summary calls", "h1"))
    story.append(P("Precipitation type, storm hazard and historical analogs — "
                   "all computed, all with documented logic.", "sub"))
    story.append(fit_image(img_paths["chips"], avail_w * 0.42, 66))
    story.append(Spacer(1, 6))
    lw = (avail_w - 14) / 2
    left = [P("Thermodynamic precip type", "h2"),
            P("Printed under the wind columns as a type, a confidence and a "
              "one-line reason. The decision walks the column in order; <b>the "
              "first match wins</b>."),
            Spacer(1, 4),
            table(["#", "Test", "Result"],
                  [[TD("1"), TD("Minimum dewpoint depression above 400 hPa &gt; "
                                "5 °C"),
                    TD("<b>None</b> · High — column too dry")],
                   [TD("2"), TD("No melting layer (wet-bulb-zero missing or &lt; "
                                "150 m AGL) and surface wet bulb &lt; –1.5 "
                                "°C"),
                    TD("<b>Snow</b> · High")],
                   [TD("3"), TD("Same, but surface wet bulb warmer"),
                    TD("<b>Rain</b> · Medium-High")],
                   [TD("4"), TD("Surface wet bulb &gt; +1.0 °C"),
                    TD("<b>Rain</b> · High")],
                   [TD("5"), TD("Surface wet bulb &gt; –0.5 °C <i>and</i> "
                                "a warm nose (T &gt; 0.5 °C above 600 m)"),
                    TD("<b>Freezing Rain</b> · Medium-High")],
                   [TD("6"), TD("Surface wet bulb &lt; –2.5 °C <i>and</i> "
                                "no warm nose"),
                    TD("<b>Snow</b> · High")],
                   [TD("7"), TD("Warm nose <i>and</i> cold layer deeper than 600 m"),
                    TD("<b>Sleet / Ice Pellets</b> · Medium")],
                   [TD("8"), TD("Anything else"),
                    TD("<b>Wintry Mix</b> · Medium")]],
                  [lw * 0.06, lw * 0.58, lw * 0.36])]
    right = [P("Storm hazard", "h2"),
             P("The red chip. Also a first-match ladder, ordered most to least "
               "severe, evaluated in <b>knots</b> even though the kinematics table "
               "prints m/s."),
             Spacer(1, 4),
             table(["#", "Label", "Trigger"],
                   [[TD("1"), TD("Significant Supercell / Large Hail"),
                     TD("(SCP ≥ 4 and MUCAPE ≥ 1500) <b>or</b> (SHIP "
                        "≥ 1.5 and MUCAPE ≥ 1500 and shear ≥ 40 kt)")],
                    [TD("2"), TD("Tornado Potential"),
                     TD("SBCAPE ≥ 500 and 0–1 SRH ≥ 150 and LCL &lt; "
                        "1000 m and shear ≥ 35 kt")],
                    [TD("3"), TD("Severe Wind &amp; Hail"),
                     TD("MUCAPE ≥ 1000 and shear ≥ 35 kt and PWAT &gt; "
                        "1.6 in")],
                    [TD("4"), TD("Severe Hail"),
                     TD("MUCAPE ≥ 1000 and shear ≥ 35 kt and PWAT ≤ "
                        "1.6 in")],
                    [TD("5"), TD("Strong Downburst"),
                     TD("SBCAPE ≥ 800 and surface RH &lt; 50% and LCL &gt; "
                        "1500 m")],
                    [TD("6"), TD("Marginal Severe"),
                     TD("(MUCAPE ≥ 1500 and shear ≥ 20 kt) <b>or</b> "
                        "(MUCAPE ≥ 400 and shear ≥ 40 kt)")],
                    [TD("7"), TD("General Thunderstorms"), TD("MUCAPE ≥ 150")],
                    [TD("8"), TD("No Significant Hazard"), TD("Everything else")]],
                   [lw * 0.06, lw * 0.32, lw * 0.62]),
             Paragraph("Because it stops at the first match, a high-end supercell "
                       "environment will never print “Tornado Potential”. "
                       "Read STP, SCP and SHIP — not just the chip.",
                       ST["warn"])]
    story.append(two_col(left, right, lw=lw))

    # ---- 18 · SARS -------------------------------------------------------
    start_page("SARS analogs")
    story.append(P("SARS — sounding analogs", "h1"))
    story.append(P("The bottom-center box. What happened historically on the days "
                   "that looked most like this one.", "sub"))
    lw = avail_w * 0.55
    left = [P("The Sounding Analog Retrieval System matches this profile against a "
              "historical database and reports what actually happened on the "
              "closest days."),
            Spacer(1, 4),
            B("Up to three closest supercell analogs, <b>colored by outcome</b>: "
              "red SIGTOR, orange WEAKTOR, blue NONTOR."),
            B("Up to three closest significant-hail analogs with the reported size "
              "in inches, red at 2.00 in or larger."),
            B("Loose-match counts, then the headline probabilities: <b>SARS: n% "
              "TOR</b> and <b>SARS: n% SIG</b>. The sample sounding matched 3 "
              "loose supercell analogs for a 33% TOR figure — read loose-match "
              "percentages with the match count in mind."),
            B("<b>“No Quality Matches”</b> — the database ran and "
              "found nothing close."),
            B("<b>“SARS unavailable”</b> — the database files were "
              "missing entirely. Different meaning; check before you trust a 0%.")]
    right = [fit_image(img_paths["sars"], avail_w - lw - 14, 200)]
    story.append(two_col(left, right, lw=lw))
    story.append(Spacer(1, 8))
    story.append(P("SARS is an <i>analog</i> method: it is only as good as the "
                   "coverage of the database for environments like the current one. "
                   "Rare or out-of-season profiles legitimately return no quality "
                   "matches, and that absence is information — it is not a "
                   "low-risk signal."))

    # ---- 19 · working the chart -----------------------------------------
    start_page("Working the chart")
    story.append(P("Working the chart", "h1"))
    story.append(P("Three ordered checklists. Read in this sequence and the summary "
                   "chips become confirmation rather than conclusion.", "sub"))
    colw = (avail_w - 28) / 3
    col_a = [P("A · Severe convective", "h2"),
             B("<b>Banner first.</b> Analysis, Observed or Forecast? Which site, "
               "which cycle? Confirm the site is the one you asked for."),
             B("<b>Moisture.</b> PWAT, surface dewpoint, and how deep the moist "
               "layer runs on the traces."),
             B("<b>Instability.</b> Read the parcel row matching the expected storm "
               "base — SB/ML for surface-based, MU for elevated. Note the "
               "CIN."),
             B("<b>Lapse rates.</b> The top-right inset. Steep 700–500 "
               "supports hail."),
             B("<b>Shear.</b> 0–6 km bulk shear and EBWD — will storms "
               "organize at all?"),
             B("<b>Low-level spin.</b> 0–1 km SRH, effective SRH, LCL height, "
               "critical angle."),
             B("<b>Hodograph shape.</b> Curved or straight; how far the RM marker "
               "sits from the trace."),
             B("<b>Composites.</b> STP, SCP, SHIP, EHI — as a sanity check on "
               "the above."),
             B("<b>The downdraft side.</b> Theta-e minimum, the downdraft parcel, "
               "surface RH."),
             B("<b>The hazard chip, last.</b> As a summary of what you have "
               "already read.")]
    col_b = [P("B · Winter precipitation type", "h2"),
             B("<b>Use Observed if you can.</b> Model soundings smooth exactly the "
               "shallow warm and cold layers that decide precipitation type."),
             B("<b>Find the cyan 0 °C isotherm</b> and every point where the "
               "temperature trace crosses it."),
             B("<b>Switch to the blue wet-bulb trace.</b> Melting follows the wet "
               "bulb, not the temperature — and evaporative cooling can push "
               "it below freezing when the temperature is still above."),
             B("<b>Hunt for a warm nose</b> above roughly 600 m. That layer is the "
               "whole freezing-rain versus sleet argument."),
             B("<b>Measure the cold layer beneath it.</b> Deeper than about 600 m "
               "refreezes drops into sleet; shallower leaves them liquid to the "
               "surface as freezing rain."),
             B("<b>Then read the chip</b> — its type, its confidence <i>and</i> "
               "its stated reason — and check it against what you just worked "
               "out."),
             B("<b>Sanity-check saturation.</b> If the traces stay far apart "
               "through the cloud layer, the “None” branch may simply be "
               "right.")]
    col_c = [P("C · Aviation, fire and general", "h2"),
             B("<b>Cloud layers:</b> where the temperature and dewpoint traces "
               "converge. Base from the LCL, top from where they split again."),
             B("<b>Icing:</b> the band between 0 and –20 °C where the "
               "traces are together."),
             B("<b>Turbulence:</b> sharp speed changes in the wind column and "
               "inversions in the temperature trace."),
             B("<b>Freezing level:</b> the FL marker and the FL row in the "
               "composites table."),
             B("<b>Mixing height:</b> follow a dry adiabat up from the forecast "
               "Max Temp until it meets the temperature trace."),
             B("<b>Fire weather:</b> low-level dewpoint depression, surface RH, "
               "and mixing height together. A deep dry-adiabatic layer with low RH "
               "is the transport-wind concern."),
             B("<b>Low-level jet:</b> the bulge in the wind column and the 1 km "
               "barbs in the hodograph corner.")]
    t = Table([[col_a, col_b, col_c]], colWidths=[colw + 14, colw + 14, colw],
              style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                ("LEFTPADDING", (0, 0), (0, 0), 0),
                                ("LEFTPADDING", (1, 0), (-1, -1), 14),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                ("TOPPADDING", (0, 0), (-1, -1), 0)]))
    story.append(t)

    # ---- 20 · pitfalls ---------------------------------------------------
    start_page("Pitfalls")
    story.append(P("Pitfalls and limitations", "h1"))
    story.append(P("Things that will otherwise cost you an hour.", "sub"))
    story.append(table(
        ["#", "Watch for", "Detail"],
        [[TD("1"), TD("Analysis and Observed disagree — by design"),
          TD("Analysis is hour 0 of a model at the nearest BUFKIT site; Observed "
             "is a radiosonde that may be up to 12 hours old. Neither is wrong. "
             "Know which one is on your screen.")],
         [TD("2"), TD("Shear units"),
          TD("The kinematics table prints shear in <b>m/s</b>; almost every "
             "published threshold is in knots. Multiply by 1.94. The hazard chip "
             "already converts internally.")],
         [TD("3"), TD("Analysis may substitute a different site"),
          TD("It tries the three nearest BUFKIT sites within 250 km, walking HRRR "
             "→ RAP → NAMM → NAM → GFS. The title carries the "
             "site actually used — read it.")],
         [TD("4"), TD("Observed coverage is thin"),
          TD("Radiosonde launch sites only, roughly 70 across the US. "
             "International sites resolve solely through the University of Wyoming "
             "feed.")],
         [TD("5"), TD("BUFKIT heights are derived"),
          TD("Heights in Analysis and Forecast modes are computed hydrostatically "
             "from the pressure, temperature and dewpoint profile rather than "
             "reported directly.")],
         [TD("6"), TD("“---” and “N/A” mean <i>not "
                      "computable</i>, not zero"),
          TD("Most common for effective SRH, EBWD and the critical angle when no "
             "effective inflow layer exists. Treat them as missing data, not as a "
             "benign reading.")],
         [TD("7"), TD("Showalter can render as <font face=Courier>[4] "
                      "Δ°C</font>"),
          TD("A formatting artifact in the index table — the bracketed number "
             "is the value in °C. The quantity is correct; only its "
             "presentation is wrong.")],
         [TD("8"), TD("Storm Slinky is qualitative"),
          TD("It is a visual proxy for updraft tilt and rotation. Read the shape; "
             "the displacement numbers are not a forecast.")],
         [TD("9"), TD("SARS depends on local database files"),
          TD("“SARS unavailable” means <font "
             "face=Courier>sars_supercell.txt</font> / <font "
             "face=Courier>sars_hail.txt</font> were not found. Older builds "
             "printed “*Heuristic visual proxy (DB offline)” instead.")],
         [TD("10"), TD("The hazard chip reports one label"),
          TD("It is an ordered ladder that stops at the first match. It summarizes "
             "the dominant mode; it does not enumerate every threat present.")],
         [TD("11"), TD("Forecast soundings inherit model behavior"),
          TD("Resolution, bias and update cadence all carry through. RAP and HRRR "
             "give hourly output; GFS, NAM and NAMM run on 6-hourly cycles.")],
         [TD("12"), TD("Composites degrade outside their tuning regime"),
          TD("STP, SCP, SHIP and EHI were built on warm-season Plains supercell "
             "environments. Over terrain, in the cold season, and for elevated "
             "storms, go back to the ingredients.")]],
        [w * 0.03, w * 0.24, w * 0.73]))

    # map page numbers (cover = 1, sections start at 2)
    for i, name in enumerate(section_titles):
        SECTIONS[i + 2] = name

    doc.build(story)
    print(f"Wrote {OUT_PDF} ({os.path.getsize(OUT_PDF) / 1e6:.1f} MB)")


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    src = args[0] if args else newest_render()
    print(f"Source render: {src}")
    paths, size = make_crops(src)
    print(f"Cropped {len(paths)} panels from {size[0]}x{size[1]} into {BUILD}")
    if "--crops-only" in sys.argv:
        return
    build(paths)


if __name__ == "__main__":
    main()
