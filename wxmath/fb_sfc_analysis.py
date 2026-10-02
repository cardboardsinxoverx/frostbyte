#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
The HAND surface analysis, as geometry — fronts, tropical waves, the ITCZ.

Why this exists
---------------
FrostByte already draws fronts, and has since the beginning: weather_maps'
fetch_and_plot_wpc_fronts stamps them on the surface chart. But that feed is
the WPC *National Forecast Chart* ArcGIS service (outlooks/natl_fcst_wx_chart,
"Day 1 Fronts"), and it is two things it does not say it is:

  * a FORECAST, not the analysis -- which is why the caller refuses to draw it
    at F000 archive hours or at any forecast hour, and
  * CONUS-shaped: the service's own fullExtent is 10N-91N, 150.6W-2.2W. Nothing
    south of 10N exists in it at all.

So the deep tropics -- the half of the chart a forecaster actually opens the
TAFB surface analysis for -- have never been drawn here. That chart carries
three families this module adds:

  TROPICAL WAVES   the easterly-wave axes TAFB analyzes, one per wave
  ITCZ / MONSOON   the convergence belt, drawn as one line across the basin
  FRONTS           the real ANALYSIS, hemispheric, not the Day 1 forecast

Where the NHC gets them
-----------------------
Evan asked, looking at the 06Z TAFB chart: "idk where the NHC gets them here."

The answer is that TAFB does not get them from anywhere -- TAFB *is* one of
the four desks that draw them. The chart is the UNIFIED SURFACE ANALYSIS, a
single hand analysis stitched every six hours by WPC (North America), OPC (the
open Atlantic and Pacific), NHC/TAFB (the tropics) and HFO (Hawaii). The
picture is the deliverable, but the vertices survive in text products, and
those are what this module reads:

  ASUS02 KWBC (CODSUS)  the coded surface bulletin -- the whole unified
                        analysis as lat/lon polylines, in TENTHS of a degree,
                        every three hours. HIGHS / LOWS / COLD / WARM / STNRY /
                        OCFNT / TROF. ASUS01 is the same bulletin rounded to
                        whole degrees, kept here as the fallback.

  AXNT20 / AXPZ20       the TAFB Tropical Weather Discussions. The wave axes
                        and the ITCZ / monsoon trough are not coded anywhere;
                        they are written in prose, and the prose is regular
                        enough to read: "A tropical wave has its axis near 53W
                        from 02N to 18N", "The ITCZ continues from 10N32W to
                        09N51W."

  AXPQ20 (WFO Guam)     the west Pacific monsoon trough, 130E to 180, about
                        once a day. Read for its POSITIONS only -- some days
                        it writes the trough by island ("through Chuuk,
                        Pohnpei, and Kosrae"), and a parser that turned
                        island names into a polyline would be inventing
                        positions rather than reading them; a day written
                        that way is no line (see parse_guam).

...and the basins nobody analyzes
---------------------------------
Between them TAFB's two discussions cover the Atlantic to the African coast
and the East Pacific out to 140W, north of the equator, and Guam's the west
Pacific from 130E to the date line. The rest of it -- the Indian Ocean
monsoon trough, the South China Sea, the central Pacific, the southern-
hemisphere branches -- is drawn by no desk that publishes coordinates, and
a globe that simply stopped at the desks' edges would be telling the reader
the belt stops there.

So where no desk analyzes, the belt is DETECTED, by the suite's own
weather_maps.locate_itcz -- the zonal-wind reversal and the trade confluence
in an 850 hPa mesh, the same code and the same thresholds the sector charts'
--itcz flag draws. It runs on one global GFS 0.25 deg analysis of u/v at
850 hPa, per basin box, and its output is kept apart from TAFB's on the wire
(`src`: "tafb" or "gfs") and labelled apart on the map. The two are not the
same claim: one is where a forecaster put the line and the other is where the
model's wind field says it is, and when they disagree the analyst is the one
who saw the scatterometer. The boxes deliberately do not overlap TAFB's --
two lines for one belt is worse than one.

Kept dependency-light on the paths that can be: `requests`, `re` and the
standard library. The detector's weather_maps import and its GRIB decode are
lazy, inside the one function that needs them, so a caller that wants only
the fronts and the waves never pays for the plotting stack.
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

import base64
import io
import json
import logging
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("fb_sfc_analysis")

HERE = _fb_sources.ROOT

# NWS asks every client to send a descriptive User-Agent with contact info --
# wwa_overlay's own _UA, worded for this fetch.
_UA = "FrostByte-WX/1.0 (surface analysis overlay; usmclane92@gmail.com)"

API = "https://api.weather.gov"
# Where a built analysis is kept between fetches, and for how long.
#
# The overlay bundle is rebuilt on a FIVE MINUTE rota, because radar is two
# minutes old at worst and a warning is issued the moment it is issued. This
# layer is not on that clock at all: the coded bulletin is a three-hourly
# product and TAFB writes four discussions a day. Refetching it every five
# minutes would be seven requests to api.weather.gov an hour for eighty-four
# copies of the same analysis.
#
# So it lands on disk and is reused for twenty minutes -- the same window
# frostbyte_gui gives the storm globe (STORM_GLOBE_FRESH_S) and for the same
# reason: the map cannot be more than twenty minutes late to a product that
# only moves every three hours, and that is not a difference a reader can
# see. The builder runs in a fresh SUBPROCESS every time, so the cache has to
# outlive the process; a module-level memo would never be hit.
#
# It lives under fb_paths.CACHE_DIR, not next to this file. An installed
# app's code dir is read-only (/opt/frostbyte/app in the .deb), so a cache
# rooted there was never written: every five-minute overlay subprocess and
# every view move refetched CODSUS, both TAFB discussions and a global GFS
# GRIB, 25-60 s each, and the satellite and radar sheets behind it arrived
# that much late. A dev checkout resolves CACHE_DIR back to <repo>/cache,
# the same file as before.
try:
    import fb_paths
    CACHE_FILE = os.path.join(fb_paths.CACHE_DIR, "sfc_analysis.json")
except ImportError:
    CACHE_FILE = os.path.join(HERE, "cache", "sfc_analysis.json")
CACHE_FRESH_S = 20 * 60
# The coded surface bulletin, best precision first. ASUS02 codes every vertex
# in tenths of a degree (7 digits: LLLGGGG); ASUS01 is the same analysis
# rounded to whole degrees (4-5 digits: LLGG or LLGGG). Same VALID hour, same
# feature list -- so ASUS01 is a fallback, never a supplement, and mixing them
# would draw the same front twice a tenth of a degree apart.
CODSUS_WMO = ("ASUS02", "ASUS01")
# THE BULLETIN'S DOMAIN ALTERNATES, and this is the whole reason more than
# one issuance is read. At the main synoptic hours (00/06/12/18Z) it carries
# the hemispheric unified analysis -- 180W to Greenwich, the equator to the
# pole, ~112 lines. The off-hour updates (03/09/15/21Z) re-analyze North
# America and the adjacent oceans only: today's 09Z ran 162W to 26W and
# 19N to 82N in 71 lines, and "newest wins" halved the map every other
# issuance, with the Atlantic fronts dying in mid-ocean.
#
# That is also how the real product is read at a desk: at 09Z North America
# has a 09Z analysis and the eastern Atlantic still has the 06Z one, because
# nobody re-drew it. So the newest issuance is taken for the ground it
# covers and the most recent one that reached further fills the rest, each
# feature carrying its own hour (see fill_beyond).
CODSUS_BACK = 4            # issuances read, newest first: 12 hours of them
# How far past the newest bulletin's own features its analyzed ground is
# taken to extend. A feature from the older issuance inside that reach is
# NOT filled in -- the newest desk analyzed there and chose not to draw it
# -- and one that crosses the seam is clipped at it. Five degrees is a
# guess at where a reduced-domain analysis stops looking, made in the
# conservative direction: too wide costs a stale front three hours near
# the seam, too narrow resurrects one the newer analysis dissolved.
CODSUS_SEAM_DEG = 5.0
# TAFB's two. Order is display order, not preference: both are read.
TWD_WMO = ("AXNT20", "AXPZ20")

# ---------------------------------------------------------------------------
# The palette
# ---------------------------------------------------------------------------
# One decision, held here, shipped ON THE WIRE -- the browser never names a
# color of its own, exactly as fb_globe_overlays.nws ships wwa_overlay's alert
# colors rather than letting the page invent them.
#
# These are COPIES of the drawn charts' own choices (weather_maps'
# fetch_and_plot_wpc_fronts get_style, and ITCZ_COLOR), not a re-tune: the
# globe and the surface chart must not disagree about what blue means.
# test_sfc_analysis pins every one of them against weather_maps, so a retuned
# chart breaks the TEST rather than the map.
FRONT_COLORS = {
    "cold":  "#0000FF",     # matplotlib 'blue'
    "warm":  "#FF0000",     # matplotlib 'red'
    "stnry": "#FF0000",     # red half, blue half -- see STNRY_ALT
    "ocfnt": "#800080",     # matplotlib 'purple'
    "trof":  "#FF8C00",     # the chart's dashed trough
}
STNRY_ALT = "#0000FF"       # the blue half of a stationary front
# The H / L stamps, in fetch_and_plot_wpc_pressure_centers' own two colors.
CENTER_COLORS = {"H": "#0000FF", "L": "#FF0000"}
# The chart's tropical-wave yellow and ITCZ rose-magenta. ITCZ_COLOR's own
# comment in weather_maps names both, and names them as the two that have to
# stay clear of the fronts (blue/red/purple) and the troughs (orange).
WAVE_COLOR = "#FFE300"
ITCZ_COLOR = "#FF2E9A"
# weather_maps._itcz_dashes at scale 1: the WMO ITCZ pattern -- long dash,
# gap, dot, gap, dot, gap. Shipped so the browser strokes the same line the
# charts do instead of guessing at a dash array.
ITCZ_DASHES = (14.0, 5.0, 0.1, 5.0, 0.1, 5.0)

# The TC symbols the drawn tropical products use (tropical_outlook_atl's
# icon_dir set). Shipped as base64 PNGs so the page draws Evan's own artwork
# rather than a canvas approximation of it.
SYMBOL_FILES = {"hu": "hurricane.png",
                "ts": "tropical_storm.png",
                "td": "tropical_depression.png"}
# How tall a symbol travels. It is drawn at ~26 CSS px, so 64 covers a 2x
# display with room to spare and costs about 2 KB of base64 each -- against a
# bundle whose satellite sheet is measured in megabytes, three of these are
# free.
SYMBOL_PX = 64


# ---------------------------------------------------------------------------
# Fetching text products
# ---------------------------------------------------------------------------
def _get_json(url, timeout=20):
    r = requests.get(url, timeout=timeout, headers={"User-Agent": _UA})
    r.raise_for_status()
    return r.json()


# One listing per product CODE per process. Three products are read and two
# of them (AXNT20, AXPZ20) share the TWD listing, so without this the
# builder asks api.weather.gov for the same index twice in the same second.
_INDEX = {}


def _index(kind, timeout=20):
    if kind not in _INDEX:
        _INDEX[kind] = _get_json(f"{API}/products/types/{kind}",
                                 timeout=timeout)
    return _INDEX[kind]


def products(wmo, timeout=20, back=1):
    """Up to `back` issuances of one WMO product, NEWEST FIRST, each as
    (text, issued datetime).

    api.weather.gov indexes text products by their four-letter code (COD for
    the coded bulletins, TWD for the discussions) and then by WMO collective
    id, so this is one listing and then a fetch per issuance wanted. The
    listing is already newest-first, which is what makes "the most recent
    issuance that reached further" a simple walk down it.
    """
    kind = "COD" if wmo.startswith("ASUS") else "TWD"
    idx = _index(kind, timeout=timeout)
    out = []
    for p in idx.get("@graph", []):
        if str(p.get("wmoCollectiveId", "")).upper() != wmo:
            continue
        doc = _get_json(f"{API}/products/{p['id']}", timeout=timeout)
        out.append((doc.get("productText") or "", _iso(p.get("issuanceTime"))))
        if len(out) >= back:
            break
    return out


def latest_product(wmo, timeout=20):
    """The newest issuance of one WMO product, as (text, issued datetime).
    Returns (None, None) when the office has not issued one, which is a real
    answer -- TAFB writes AXNT20 four times a day and there are hours with
    nothing newer to read."""
    got = products(wmo, timeout=timeout, back=1)
    return got[0] if got else (None, None)


def _iso(s):
    """An API timestamp as an aware UTC datetime, or None."""
    try:
        return datetime.fromisoformat(str(s)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _stamp(dt):
    """A datetime worded the way the drawn charts word an analysis hour:
    '09Z 9 Sep'. Same shape fb_globe_overlays._spc_stamp produces for the
    outlooks, so the globe's key line reads in one voice."""
    return f"{dt:%H}Z {dt.day} {dt:%b}" if dt else ""


# ---------------------------------------------------------------------------
# The coded surface bulletin
# ---------------------------------------------------------------------------
CODSUS_KINDS = {"COLD": "cold", "WARM": "warm", "STNRY": "stnry",
                "OCFNT": "ocfnt", "TROF": "trof"}
CODSUS_CENTERS = {"HIGHS": "H", "LOWS": "L"}


def _codsus_point(tok):
    """One coded vertex as (lon, lat), or None.

    Two codings, told apart by length, because the two bulletins use two:

        7 digits  ASUS02, tenths:        '3880973' -> 38.8N  97.3W
        4-5       ASUS01, whole degrees: '38097' -> 38N 97W, '4191' -> 41N 91W

    Latitude is north and longitude is WEST throughout: the unified analysis
    runs from the dateline east to the African coast and the bulletin has no
    hemisphere flag, so a token is only ever a northern, western point. A
    value that cannot be one is refused rather than folded onto the map
    somewhere plausible.
    """
    tok = str(tok).strip()
    if not tok.isdigit():
        return None
    if len(tok) == 7:
        lat, lon = int(tok[:3]) / 10.0, int(tok[3:]) / 10.0
    elif len(tok) in (4, 5):
        lat, lon = float(int(tok[:2])), float(int(tok[2:]))
    else:
        return None
    if lat > 90.0 or lon > 180.0:
        return None
    return (-lon, lat)


def _codsus_valid(text, issued):
    """When the bulletin's analysis is valid, as a datetime.

    The VALID line is `VALID 090909Z`, and its first four digits are NOT
    unambiguous from one issuance: on 9 September every sample reads 0909,
    whichever pair is the day. What IS unambiguous is the last pair -- the
    analysis hour, 03 / 06 / 09 / ... -- and the date the API already told us
    the product was issued on. So the hour comes from the bulletin and the
    date from the issuance, stepped back a day when that would put the
    analysis in the future of the product that carries it.

    An analysis stamped an hour it cannot have is worse than one stamped
    nothing, so a VALID line that will not read leaves the caller with the
    issuance time and says so by returning it unchanged.
    """
    m = re.search(r"^VALID\s+(\d{6})Z?\s*$", text or "", re.M)
    if not m or issued is None:
        return issued
    hour = int(m.group(1)[4:6])
    if hour > 23:
        return issued
    at = issued.replace(hour=hour, minute=0, second=0, microsecond=0)
    return at - timedelta(days=1) if at > issued else at


def parse_codsus(text, issued=None):
    """The coded surface bulletin as geometry.

    Returns {"fronts": [...], "centers": [...], "valid": datetime|None}.

    Line shapes:

        HIGHS 1029 4591141 1030 4421106 ...     pressure, point, pressure, ...
        COLD  3790998 3701013 3741041           a polyline, one front

    HIGHS / LOWS alternate strictly, and they have to be read by POSITION
    rather than by token length: '1029' is a four-digit pressure and, in the
    ASUS01 coding, '1029' is also a perfectly good vertex at 10N 29W.

    ASUS02 WRAPS: a long HIGHS run continues on the next line with no keyword
    on it. A line of bare numbers is therefore a continuation of whatever
    section it follows, which is also why a front is accumulated until the
    next keyword rather than closed at the newline.
    """
    fronts, centers = [], []
    mode, buf = None, []

    def flush():
        """One finished section -- keyword line plus every line that wrapped
        off it -- read as a whole.

        BUFFERED rather than read line by line, because the wrap lands mid
        pair: ASUS02 ends a HIGHS line on a bare '1017' and opens the next
        with the point that millibar reading belongs to. Read a line at a
        time and that pressure has no point to pair with, so it decodes as a
        centre of its own at 10N 17W -- four phantom highs and lows in the
        middle of the Atlantic, which is exactly what the first cut drew.
        """
        if not mode or not buf:
            return
        if mode in ("H", "L"):
            # pressure / point / pressure / point. Exact in the ASUS02
            # coding, where a point is always seven digits and can never be
            # mistaken for a millibar reading; ASUS01's four-digit points
            # could be, so the pairing is anchored at the keyword and a
            # token only counts as a pressure when what follows it reads as
            # a position.
            i = 0
            while i < len(buf):
                mb = None
                if (len(buf[i]) <= 4 and buf[i].isdigit()
                        and 900 <= int(buf[i]) <= 1090
                        and i + 1 < len(buf)
                        and _codsus_point(buf[i + 1]) is not None):
                    mb, pt = int(buf[i]), _codsus_point(buf[i + 1])
                    i += 2
                else:
                    pt = _codsus_point(buf[i])
                    i += 1
                if pt is None:
                    continue
                centers.append({"kind": mode, "lon": round(pt[0], 2),
                                "lat": round(pt[1], 2),
                                **({"mb": mb} if mb else {})})
            return
        pts = []
        for t in buf:
            pt = _codsus_point(t)
            if pt is None:
                continue
            p = [round(pt[0], 2), round(pt[1], 2)]
            # The bulletin repeats a vertex where two features meet (a
            # stationary front handing off to a cold front writes the shared
            # point twice). A zero-length segment is a wasted pip on every
            # front symbol the browser walks, so it never reaches the wire.
            if not pts or pts[-1] != p:
                pts.append(p)
        if len(pts) >= 2:
            fronts.append({"kind": mode, "pts": pts})

    for raw in (text or "").splitlines():
        toks = raw.split()
        if not toks:
            continue
        head = toks[0].upper()
        if head in CODSUS_KINDS or head in CODSUS_CENTERS:
            flush()
            mode = CODSUS_KINDS.get(head) or CODSUS_CENTERS[head]
            buf = toks[1:]
        elif mode is not None and all(t.isdigit() for t in toks):
            # A WRAPPED continuation. ASUS02 runs a long list past the line
            # width and picks it up in column 1 with no keyword, so a line of
            # bare numbers belongs to whatever section it follows -- there is
            # nothing else it could belong to.
            buf += toks
        else:
            flush()
            mode, buf = None, []
    flush()
    return {"fronts": fronts, "centers": centers,
            "valid": _codsus_valid(text, issued)}


def _reach(coded, pad=CODSUS_SEAM_DEG):
    """The box a bulletin's own features span, padded out to the ground it
    is taken to have analyzed -- (w, e, s, n) in signed longitude, or None
    for a bulletin with nothing in it. The features are the only statement
    of the domain the product makes; there is no header line for it."""
    xs = ([p[0] for f in coded["fronts"] for p in f["pts"]]
          + [c["lon"] for c in coded["centers"]])
    ys = ([p[1] for f in coded["fronts"] for p in f["pts"]]
          + [c["lat"] for c in coded["centers"]])
    if not xs:
        return None
    return (min(xs) - pad, max(xs) + pad, min(ys) - pad, max(ys) + pad)


def fill_beyond(newest, older):
    """The newest bulletin, plus whatever an older one drew BEYOND its reach.

    Returns (coded, filled_from): the merged {"fronts", "centers", "valid"}
    and the valid time of the issuance that filled it, or None when nothing
    was filled -- which is the normal case at a main synoptic hour, where
    the newest bulletin is the hemispheric one and reaches everywhere.

    Walks `older` newest-first and stops at the FIRST issuance that adds
    anything: the hemispheric issuances cover the world, so one fill is the
    whole fill, and reading on would only stack a third hour's features
    against the second's.

    A front that crosses the seam is CLIPPED there rather than kept or
    dropped whole. Kept whole, its inner part would run through ground the
    newer desk re-analyzed and chose to draw differently -- a stale front
    beside a fresh one. Dropped whole, its outer part would vanish for
    three hours from ground nobody re-analyzed at all. A front that stops
    at the seam is the honest reading of both facts, and its hour is on
    it for the hover.
    """
    fronts = list(newest["fronts"])
    centers = list(newest["centers"])
    merged = {"fronts": fronts, "centers": centers, "valid": newest["valid"]}
    box = _reach(newest)
    if box is None:
        return merged, None

    def outside(lon, lat):
        return not (box[0] <= lon <= box[1] and box[2] <= lat <= box[3])

    for old in older:
        stamp = _stamp(old.get("valid"))
        tag = {"at": stamp} if stamp else {}
        added = 0
        for f in old["fronts"]:
            run = []
            for p in list(f["pts"]) + [None]:
                if p is not None and outside(p[0], p[1]):
                    run.append(p)
                    continue
                if len(run) >= 2:
                    fronts.append({"kind": f["kind"], "pts": run, **tag})
                    added += 1
                run = []
        for c in old["centers"]:
            if outside(c["lon"], c["lat"]):
                centers.append({**c, **tag})
                added += 1
        if added:
            log.info("surface analysis: %d feature(s) filled in from the %s "
                     "issuance beyond the newest one's reach", added,
                     stamp or "older")
            return merged, old.get("valid")
    return merged, None


# ---------------------------------------------------------------------------
# The TAFB discussions: tropical waves, and the ITCZ / monsoon trough
# ---------------------------------------------------------------------------
# A section header in a TWD is its own line, dotted at both ends:
#     ...TROPICAL WAVES...
_SECTION = re.compile(r"^\s*\.\.\.\s*(.+?)\s*\.\.\.\s*$", re.M)
# "20N17W", "09N 51W", "03.4S140W" -- a full position, both halves present.
# Both halves are REQUIRED, which is exactly what keeps the convection prose
# out: "from 05N to 10N between 33W and 40W" carries four bare coordinates and
# not one position, so it contributes nothing.
_POS = re.compile(r"\b(\d{1,2}(?:\.\d)?)\s*([NS])\s*(\d{1,3}(?:\.\d)?)\s*([EW])\b",
                  re.I)
# The axis of a wave: "has its axis near 53W", "is along 84W", "axis along 98W",
# "is analyzed along 69W". The participle is optional and was missing: the
# 27 Sep 2026 AXNT20 wrote its one wave "is analyzed along 69W", read as no
# wave at all, and the globe struck the Tropical waves row out.
_AXIS = re.compile(r"\b(?:axis|wave)\s+(?:is\s+)?"
                   r"(?:(?:now\s+)?(?:analyzed|located|positioned)\s+)?"
                   r"(?:near|along|at)\s+"
                   r"(\d{1,3}(?:\.\d)?)\s*([EW])\b", re.I)
# The domain sentence every TWD opens with: "from the Equator to 31N",
# "from 03.4S to 30N". It is what a wave written only as "north of 03N" is
# drawn UP to, so it is read rather than assumed.
_DOMAIN = re.compile(r"\bfrom\s+(?:the\s+)?(equator|\d{1,2}(?:\.\d)?\s*[NS])"
                     r"\s+(?:and\s+)?to\s+(\d{1,2}(?:\.\d)?)\s*([NS])", re.I)


def _signed(val, hemi):
    v = float(val)
    return -v if hemi.upper() in ("S", "W") else v


def _lat(txt):
    m = re.match(r"\s*(\d{1,2}(?:\.\d)?)\s*([NS])\s*$", txt or "", re.I)
    return _signed(m.group(1), m.group(2)) if m else None


def _sections(text):
    """A TWD split into {section header (upper): body}. The preamble -- the
    domain sentence, which is not under any header -- rides under ''."""
    out, marks = {}, list(_SECTION.finditer(text or ""))
    out[""] = (text or "")[:marks[0].start()] if marks else (text or "")
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        key = m.group(1).upper()
        # A TWD can repeat a header (the Guam product writes MONSOON
        # TROUGH... twice); keep both bodies rather than the last one.
        out[key] = out.get(key, "") + "\n" + text[m.end():end]
    return out


def _domain(text, fallback=(0.0, 31.0)):
    """(south, north) of the basin this discussion covers, from its own
    opening sentence. A wave written as 'north of 03N' with no top is drawn
    to the top of the domain that analyzed it -- which is a real edge, not a
    guess: TAFB stops at 31N in the Atlantic because that is where its
    responsibility stops."""
    m = _DOMAIN.search(text or "")
    if not m:
        return fallback
    lo = 0.0 if m.group(1).lower() == "equator" else (_lat(m.group(1)) or 0.0)
    hi = _signed(m.group(2), m.group(3))
    return (min(lo, hi), max(lo, hi))


# WHERE A WAVE'S OPEN END IS WRITTEN AS A PLACE. TAFB often ends an axis
# sentence with land rather than a latitude -- "from 06N northward to
# southern Mexico", "north of 03N through Guatemala", "south of 21N and
# extends southward into central Colombia". Without this the open end ran
# to the domain edge: an East Pacific wave drawn solid over Mexico to 28N,
# an 84W wave through Honduras, Cuba and the Gulf. The latitude is the
# rough middle of the named place, which is what "to" or "into" it means
# at the scale of a wave axis. It is only ever used to SHORTEN an end the
# desk left open, never to draw through a place, so it cannot put a wave
# anywhere the desk did not. Longest names are tried first, so "southern
# Mexico" wins over "Mexico" and "Gulf of Honduras" over "Honduras".
WAVE_PLACES = {
    # Mexico and Central America: the East Pacific's north-open waves
    "gulf of tehuantepec": 15.5, "isthmus of tehuantepec": 17.0,
    "tehuantepec": 16.0, "oaxaca": 17.0, "chiapas": 16.5,
    "guerrero": 17.5, "michoacan": 19.0, "colima": 19.2, "jalisco": 20.5,
    "southern mexico": 17.0, "s mexico": 17.0, "se mexico": 17.0,
    "southeastern mexico": 17.0, "southeast mexico": 17.0,
    "southwestern mexico": 18.5, "sw mexico": 18.5,
    "central mexico": 20.5, "mexico": 19.0,
    "yucatan peninsula": 19.5, "yucatan": 19.5, "bay of campeche": 20.0,
    "guatemala": 15.5, "belize": 17.0, "el salvador": 13.8,
    "gulf of honduras": 16.2, "gulf of fonseca": 13.2,
    "eastern honduras": 15.0, "e honduras": 15.0, "honduras": 14.8,
    "nicaragua": 12.9, "costa rica": 9.9, "gulf of panama": 8.0,
    "panama": 8.5, "central america": 13.0,
    # northern South America: the Caribbean's south-open waves
    "venezuela-colombia border": 7.0, "colombia-venezuela border": 7.0,
    "northern colombia": 9.0, "n colombia": 9.0,
    "central colombia": 5.0, "colombia": 4.5,
    "western venezuela": 8.0, "eastern venezuela": 8.0, "venezuela": 7.0,
    "guyana": 5.0, "suriname": 4.0, "french guiana": 4.0,
    "the guianas": 4.5, "northern brazil": 2.0, "ecuador": -1.5,
    # the islands
    "trinidad": 10.5, "hispaniola": 19.0, "haiti": 19.0,
    "dominican republic": 19.0, "puerto rico": 18.2, "jamaica": 18.1,
    "cuba": 21.5, "windward islands": 13.0, "leeward islands": 17.0,
    "lesser antilles": 15.0, "bahamas": 24.5,
}
_WAVE_PLACE_RE = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in
                      sorted(WAVE_PLACES, key=len, reverse=True)) + r")\b",
    re.I)
# The words that hand an open end to a place. Read only up to the motion
# clause: "moving westward toward Central America" is where the wave is
# GOING, not how far its axis reaches.
_WAVE_DEST = re.compile(r"\b(?:through|into|to|across|over|along)\b", re.I)
_WAVE_MOTION = re.compile(r"\b(?:moving|moves|move)\b", re.I)


def _wave_cap(tail, northward):
    """The latitude an open end runs to when the axis sentence names a
    place for it, or None. `northward` picks the far end of several named
    places: "through Costa Rica, Nicaragua and E Honduras" ends at
    Honduras going north, and "into Venezuela and Colombia" at the southern
    of the two going south."""
    reach = _WAVE_MOTION.split(tail)[0]
    dest = _WAVE_DEST.search(reach)
    if not dest:
        return None
    lats = [WAVE_PLACES[m.group(1).lower()]
            for m in _WAVE_PLACE_RE.finditer(reach[dest.start():])]
    if not lats:
        return None
    return max(lats) if northward else min(lats)


def _merge_twin_waves(waves, sep_deg=2.0):
    """One wave per axis across the two discussions.

    AXNT20 and AXPZ20 both describe a wave that crosses Central America,
    each over its own side of the isthmus, and concatenated they drew the
    same axis twice. Two waves from DIFFERENT basins within `sep_deg` of
    longitude whose bands overlap are one wave: it is drawn once, over the
    union of the two bands, and each end keeps whatever the discussion that
    supplied it said about that end (open, or run to the domain edge)."""
    out = []
    for w in waves:
        twin = None
        for k in out:
            if (k["basin"] != w["basin"]
                    and abs(k["lon"] - w["lon"]) <= sep_deg
                    and min(k["lat1"], w["lat1"]) > max(k["lat0"], w["lat0"])):
                twin = k
                break
        if twin is None:
            out.append(dict(w))
            continue
        lo = twin if twin["lat0"] <= w["lat0"] else w
        hi = twin if twin["lat1"] >= w["lat1"] else w
        opened = (("s" if "s" in lo.get("open", "") else "")
                  + ("n" if "n" in hi.get("open", "") else ""))
        edge = (("s" if "s" in lo.get("edge", "") else "")
                + ("n" if "n" in hi.get("edge", "") else ""))
        merged = {"lon": twin["lon"], "lat0": lo["lat0"], "lat1": hi["lat1"],
                  "basin": twin["basin"], "text": twin["text"]}
        if opened:
            merged["open"] = opened
        if edge:
            merged["edge"] = edge
        twin.clear()
        twin.update(merged)
    return out


def parse_waves(text, basin=""):
    """The tropical-wave axes in one TWD.

    Every wave gets its own paragraph, and every paragraph names one axis
    longitude and (nearly always) the latitude band it was analyzed over:

        "A tropical wave has its axis near 20W north of 03N"
        "A tropical wave has its axis near 53W from 02N to 18N"
        "A central Atlantic tropical wave has its axis near 64W from 19N
         southward"
        "A central western tropical wave has its axis near 84W, south of 19N"

    The axis is drawn as the meridional segment the text describes and NOT
    tilted, because a tilt is exactly what the text does not say. TAFB's own
    chart draws these waves leaning; one longitude is what survives into
    prose, and inventing the lean would be drawing something nobody wrote.

    THE BAND IS READ OUT OF THE AXIS SENTENCE ALONE, and this matters: the
    next sentence is nearly always about the convection, and it is written
    in the same words. "A tropical wave has its axis near 20W north of 03N,
    moving westward... Scattered moderate convection is noted from 10N to
    17N" is a wave from 3N to the top of the domain with a burst of weather
    in its middle -- read one sentence too far and it becomes a five-degree
    stub sitting inside its own thunderstorms, which is what the first cut
    drew for three of the four Atlantic waves.

    An end the desk did not state is marked OPEN, so the viewer can fade
    that run rather than claim a terminus TAFB never wrote. `open` is "n",
    "s" or "ns". Where the sentence hands that end to a place ("northward
    to southern Mexico", "through Guatemala") it stops at the place (see
    WAVE_PLACES); where it names nothing it runs to the edge of the domain
    the desk analyzed, and `edge` says which ends did, because the viewer
    fades the whole of such a stretch and not just its last two degrees.
    """
    sec = ""
    for key, body in _sections(text).items():
        if "TROPICAL WAVE" in key:
            sec += "\n" + body
    if not sec.strip():
        return []
    south, north = _domain(_sections(text).get("", ""))
    out = []
    for para in re.split(r"\n\s*\n", sec):
        flat = " ".join(para.split())
        if not flat:
            continue
        m = _AXIS.search(flat)
        if not m:
            continue
        lon = _signed(m.group(1), m.group(2))
        # ...to the end of the AXIS SENTENCE, no further. A period that is
        # followed by whitespace ends a sentence; one inside "03.4S" is not,
        # and the lookahead is what tells them apart.
        tail = re.split(r"\.(?=\s|$)", flat[m.end():])[0]
        lo, hi = south, north
        open_end = "ns"
        span = re.search(r"\bfrom\s+(\d{1,2}(?:\.\d)?\s*[NS])\s+to\s+"
                         r"(\d{1,2}(?:\.\d)?\s*[NS])", tail, re.I)
        if span:
            a, b = _lat(span.group(1)), _lat(span.group(2))
            if a is not None and b is not None:
                lo, hi = min(a, b), max(a, b)
                open_end = ""
        else:
            # "S of 20N" is how the desk abbreviates it on a busy day, and
            # read as nothing it drew the wave across the whole domain.
            # The one-letter forms are matched in capitals only, so the
            # "s of" at the end of a word like "axis of" never counts.
            _lt = r"(\d{1,2}(?:\.\d)?\s*[NS])"
            nof = re.search(r"(?:\b(?i:north(?:ward)?)|\bN)\s+(?i:of)\s+" + _lt,
                            tail)
            sof = re.search(r"(?:\b(?i:south(?:ward)?)|\bS)\s+(?i:of)\s+" + _lt,
                            tail)
            frm = re.search(r"\bfrom\s+(\d{1,2}(?:\.\d)?\s*[NS])\s+"
                            r"(north|south)ward", tail, re.I)
            if frm and _lat(frm.group(1)) is not None:
                v = _lat(frm.group(1))
                northward = frm.group(2).lower() == "north"
                lo, hi = (v, north) if northward else (south, v)
                open_end = "n" if northward else "s"
            elif nof and (_lat(nof.group(1)) is not None):
                lo, open_end = _lat(nof.group(1)), "n"
            elif sof and (_lat(sof.group(1)) is not None):
                hi, open_end = _lat(sof.group(1)), "s"
        edge = open_end
        if open_end in ("n", "s"):
            cap = _wave_cap(tail, northward=open_end == "n")
            if cap is not None and open_end == "n" and lo + 0.5 <= cap < hi:
                hi, edge = cap, ""
            elif cap is not None and open_end == "s" and lo < cap <= hi - 0.5:
                lo, edge = cap, ""
        if hi - lo < 0.5:
            continue                      # a band that thin is a misparse
        out.append({"lon": round(lon, 2), "lat0": round(min(lo, hi), 2),
                    "lat1": round(max(lo, hi), 2), "basin": basin,
                    **({"open": open_end} if open_end else {}),
                    **({"edge": edge} if edge else {}),
                    "text": flat[:400]})
    return out


# The belt section's sentences. A period ends one, except the periods of a
# storm's title: "continues SW of T.S. Norbert from 12N120W to 10N140W" was
# cut after "T.S.", and the half carrying the positions named no trough, so
# the western half of the East Pacific trough was dropped.
_BELT_SENTENCE = re.compile(r"(?<=[.])(?<!\b[A-Z]\.[A-Z]\.)\s+")
# Where the weather around the belt starts being described.
_BELT_WX = re.compile(r"\b(?:convection|convecton|showers?|thunderstorms?|"
                      r"tstms?|rain)\b|\bwithin\s+\d+\s*(?:nm|nautical)\b",
                      re.I)
# A sentence that carries on the trough the one before it named.
_BELT_GOES_ON = re.compile(r"^\s*It\b|\bresumes\b", re.I)
_BELT_RESTART = re.compile(r"\bfrom\b", re.I)


def parse_itcz(text, basin=""):
    """The ITCZ / monsoon trough chain in one TWD.

    The section is a couple of sentences carrying a run of positions:

        "The monsoon trough enters the Atlantic near 20N17W, and continues
         southwestward to 10N32W. The ITCZ continues from 10N32W to 09N51W."

    Read SENTENCE BY SENTENCE, and only sentences that actually name the
    feature: the same section also describes the convection along the belt,
    and a sentence about showers is not a position report. Which of the two
    names a sentence uses decides which kind the run is, so the Atlantic's
    monsoon trough and the ITCZ it hands off to arrive as two lines that
    happen to share a vertex -- the way the chart draws them, with two
    labels.
    """
    sec = ""
    for key, body in _sections(text).items():
        if any(w in key for w in ("ITCZ", "INTERTROPICAL", "MONSOON")):
            sec += "\n" + body
    if not sec.strip():
        return []
    runs = []
    last_kind = None
    for sentence in _BELT_SENTENCE.split(" ".join(sec.split())):
        # THE AXIS CLAUSE ONLY. Everything from the first weather word on
        # is about the weather around the belt, and it is written with the
        # same words: "Scattered moderate convection is within 90 nm of a
        # line from 08N40W to 06N50W along the ITCZ" names the ITCZ and
        # carries two full positions, and read whole it became a second
        # 'ITCZ (TAFB)' run that fit_belts then bent to the field as if the
        # desk had analyzed it. The feature has to be named BEFORE the
        # weather too, so a line of showers "along the ITCZ" never counts.
        wx = _BELT_WX.search(sentence)
        axis = sentence[:wx.start()] if wx else sentence
        up = axis.upper()
        if "MONSOON TROUGH" in up:
            kind = "monsoon"
        elif "ITCZ" in up or "INTERTROPICAL" in up:
            kind = "itcz"
        elif last_kind and _BELT_GOES_ON.search(axis):
            # "It resumes from 13N128W to 13N139W." -- the trough the last
            # sentence named, picked up again past a break
            kind = last_kind
        else:
            last_kind = None
            continue
        last_kind = kind
        chains, pts, prev_end = [], [], 0
        for m in _POS.finditer(axis):
            lat = _signed(m.group(1), m.group(2))
            lon = _signed(m.group(3), m.group(4))
            if abs(lat) > 40.0:
                continue     # not a belt position; the section names lows too
            p = [round(lon, 2), round(lat, 2)]
            # A "from" AFTER the chain has started is the desk starting the
            # line again somewhere else: "...to 16N118W, and from 12N125W
            # to 15N140W", "then continues SW of T.S. Norbert from 12N120W".
            # Chained through, that drew a trough across the gap the desk
            # left (round a storm, as often as not). A restart at the very
            # vertex the chain stopped on is no gap and stays one line.
            if pts and _BELT_RESTART.search(axis, prev_end, m.start()) \
                    and pts[-1] != p:
                chains.append(pts)
                pts = []
            prev_end = m.end()
            if not pts or pts[-1] != p:
                pts.append(p)
        chains.append(pts)
        for pts in chains:
            if len(pts) >= 2:
                # `src` is what the viewer draws the difference with.
                # TAFB's line is where a forecaster PUT the belt; the
                # detector's is where the model's wind field says it is,
                # and a map that let the two wear the same label would be
                # flattening the difference between an analysis and a
                # diagnosis.
                runs.append({"kind": kind, "pts": pts, "basin": basin,
                             "src": "tafb", "text": sentence[:400]})
    return runs


def twd_valid(text, issued=None):
    """WHEN a discussion's positions are for, as a datetime.

    Not the issuance: TAFB writes AXNT20 at 0830Z off the 0600Z chart, and
    stamping the waves 08Z would put them an hour and a half ahead of the
    fronts beside them on the same map. Every TWD says which analysis it
    read, in its own second paragraph -- "Based on 0600 UTC surface analysis
    and satellite imagery through 0830 UTC" -- so that is the hour that
    travels. Falls back to the issuance when the sentence is missing.
    """
    m = re.search(r"\bBased\s+on\s+(\d{4})\s*UTC\s+surface\s+analysis",
                  text or "", re.I)
    if not m or issued is None:
        return issued
    hh, mm = int(m.group(1)[:2]), int(m.group(1)[2:])
    if hh > 23 or mm > 59:
        return issued
    at = issued.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return at - timedelta(days=1) if at > issued else at


def tafb(timeout=20):
    """TAFB's two discussions, read. Returns (waves, itcz, valid, issued_by).

    A basin whose product will not fetch is skipped with a log line and the
    other still ships: half the tropics analyzed beats none of it.
    """
    waves, belts, newest, got = [], [], None, []
    for wmo in TWD_WMO:
        basin = "atlantic" if wmo == "AXNT20" else "epac"
        try:
            text, issued = latest_product(wmo, timeout=timeout)
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: %s unavailable (%s)", wmo, e)
            continue
        if not text:
            continue
        waves += parse_waves(text, basin)
        belts += parse_itcz(text, basin)
        got.append(wmo)
        at = twd_valid(text, issued)
        if at and (newest is None or at > newest):
            newest = at
    return _merge_twin_waves(waves), belts, newest, got


# ---------------------------------------------------------------------------
# WFO Guam: the west Pacific monsoon trough
# ---------------------------------------------------------------------------
# AXPQ20 PGUM, about once a day near 00Z: "the Western North Pacific between
# the Equator and 25N from 130E to 180". It was left unread on the grounds
# that it writes the trough by island ("through Chuuk, Pohnpei, and Kosrae"),
# and some days it still does. But across the 80 issuances from 23 Jul to
# 27 Sep 2026 most carry the axis as positions:
#
#   "The monsoon trough enters Guam's AOR at 20N130E and extends southeast
#    through a col at 18N132E. It then continues to 13N130E, turning east
#    and passes through Guam to 14N160E, turning east-southeast to
#    12N170E, to exit the AOR at 9N180."
#
# So the positions are read and the island names are not: a run needs two
# stated positions, and a day written in islands is still no line.
#
# The desk's own shorthand is read as positions too: "9N180" (the date line
# carries no E or W), "crossing the Date Line near 7N", "beyond 25N near
# 148E", and "13N140" with the E dropped (the whole AOR is east longitude).
# Typos that cannot be a position ("185N130E", "6N1277E") match nothing.
#
# The trough is followed SENTENCE BY SENTENCE and only through sentences
# whose subject IS the trough -- "The trough then...", "It then...", "Here,
# the trough..." -- because the same section also carries positions that are
# not the axis: "a low-level circulation ... just south of the trough near
# 11.9N 157.2E", "a squall line ... from 15N131E to 16N136E", and "It's
# currently positioned north of a line from 8N130E to 20N162E".
GUAM_WMO = "AXPQ20"
# The domain sentence, as (west, east, south, north) in 0-360 longitude.
GUAM_DOMAIN = (130.0, 180.0, 0.0, 25.0)
# It is a once-a-day product. Older than this and the desk's line is a day
# behind the field it is drawn on; the detector takes the domain back.
GUAM_MAX_AGE_H = 30.0
_GUAM_SECTION = re.compile(r"^\s*(?:\.\.\.)?\s*MONSOON\s+TROUGH\s*\.\.\.\s*$",
                           re.I | re.M)
# Any other header line ends the section: "SURFACE TROUGHS...",
# "...OTHER WEATHER SYSTEMS...", "TUTT...".
_GUAM_NEXT = re.compile(r"^\s*(?:\.\.\.)?[A-Z][A-Z /()-]+\.\.\.\s*$|^\$\$",
                        re.M)
# A sentence whose subject is the trough. "A ... monsoon trough" (a second
# fragment) is one too, but it starts a new run.
_GUAM_SUBJECT = re.compile(
    r"^\s*(?:(?:today|then|finally|currently)\s+"
    r"|[\w'-]+(?:\s+[\w'-]+){0,3}\s*,\s*)*"
    r"(?:the\s+(?:(?!surface\b|trade|upper\b|tutt\b)[\w-]+\s+){0,2}trough\b"
    r"|it\b|this\s+trough\b|the\s+(?:center\s+)?axis\b"
    r"|(?P<new>an?\s+(?:[\w-]+\s+){0,2}monsoon\s+trough\b))", re.I)
# ...but not a sentence that locates the trough against a LINE (bounding
# it, not tracing it), one about where it is GOING, or an "It" the desk
# glosses as something else: "It (the moisture ribbon) then ... to near
# 25N171E".
_GUAM_NOT_AXIS = re.compile(r"\bof\s+a\s+line\b|\blooks\s+to\b|\bexpected\b"
                            r"|\bover\s+the\s+(?:next|coming)\b"
                            r"|^\s*it\s*\((?![^)]*trough)", re.I)
# "20N130E", "13.5N143E", "13N140" (E implied), "9N180". Three-digit
# longitude, not followed by another digit: "6N1277E" is nothing.
_GUAM_POS = re.compile(r"\b(\d{1,2}(?:\.\d)?)\s*([NS])\s*(\d{3}(?:\.\d)?)"
                       r"\s*([EW])?(?![\d])", re.I)
_GUAM_DATELINE = re.compile(r"\bdate\s*line\b(?:\s+to\s+the\s+east)?\s+"
                            r"(?:near|around|at|along)\s+"
                            r"(\d{1,2}(?:\.\d)?)\s*([NS])\b", re.I)
_GUAM_BEYOND = re.compile(r"\bbeyond\s+(\d{1,2}(?:\.\d)?)\s*([NS])\s+"
                          r"(?:near|at|around)\s+(\d{3}(?:\.\d)?)\s*E\b", re.I)


def _guam_positions(sentence):
    """Every position in one axis sentence, in the order it is written, as
    [lon 0-360, lat]."""
    found = []
    for m in _GUAM_POS.finditer(sentence):
        lon = float(m.group(3))
        if (m.group(4) or "E").upper() == "W":
            lon = 360.0 - lon
        found.append((m.start(), lon, _signed(m.group(1), m.group(2))))
    for m in _GUAM_DATELINE.finditer(sentence):
        found.append((m.start(), 180.0, _signed(m.group(1), m.group(2))))
    for m in _GUAM_BEYOND.finditer(sentence):
        found.append((m.start(), float(m.group(3)),
                      _signed(m.group(1), m.group(2))))
    # ...inside the AOR: "a disturbance near 8N172W" is past the date line
    # and past the desk's own edge
    return [[lon, lat] for _, lon, lat in sorted(found)
            if abs(lat) <= 40.0 and 100.0 <= lon <= GUAM_DOMAIN[1]]


def parse_guam(text):
    """The monsoon trough out of one WFO Guam discussion, as belt runs in
    the same shape parse_itcz hands back (`src` "guam", basin "west
    pacific"), longitudes in 0-360 -- the whole AOR is 130E to 180, and the
    date line stays 180 rather than wrapping to -180."""
    body = ""
    for m in _GUAM_SECTION.finditer(text or ""):
        rest = text[m.end():]
        nxt = _GUAM_NEXT.search(rest)
        body += "\n" + (rest[:nxt.start()] if nxt else rest)
    if not body.strip():
        return []
    chains, pts, kind, on_axis = [], [], "monsoon", False
    for sentence in _BELT_SENTENCE.split(" ".join(body.split())):
        wx = _BELT_WX.search(sentence)
        axis = sentence[:wx.start()] if wx else sentence
        subj = _GUAM_SUBJECT.search(axis)
        # a lower-case start is the tail of a sentence a stray full stop
        # cut in two: "...to 92C near 13N178E. before exiting ... at 12N180."
        # -- the tail of an AXIS sentence, that is, and nothing else's
        tail = on_axis and bool(re.match(r"\s*[a-z]", axis))
        on_axis = bool(subj or tail) and not _GUAM_NOT_AXIS.search(axis)
        if not on_axis:
            continue
        if subj and subj.group("new") and pts:
            chains.append((kind, pts))
            pts = []
        if "ITCZ" in axis.upper() or "INTERTROPICAL" in axis.upper():
            kind = "itcz"
        for p in _guam_positions(axis):
            if not pts or pts[-1] != p:
                pts.append(p)
    chains.append((kind, pts))
    return [{"kind": k, "pts": [[round(x, 2), round(y, 2)] for x, y in p],
             "basin": "west pacific", "src": "guam"}
            for k, p in chains if len(p) >= 2]


def guam(timeout=20, now=None):
    """WFO Guam's newest discussion, read. Returns (runs, issued), or
    ([], None) when there is none, it is older than GUAM_MAX_AGE_H, or it
    carries no run of positions -- in every one of which the detector keeps
    the west Pacific."""
    try:
        text, issued = latest_product(GUAM_WMO, timeout=timeout)
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: %s unavailable (%s)", GUAM_WMO, e)
        return [], None
    if not text or issued is None:
        return [], None
    age = ((now or datetime.now(timezone.utc)) - issued).total_seconds()
    if age > GUAM_MAX_AGE_H * 3600.0:
        log.info("surface analysis: %s is %.0f h old -- the detector keeps "
                 "the west Pacific", GUAM_WMO, age / 3600.0)
        return [], None
    runs = parse_guam(text)
    if not runs:
        log.info("surface analysis: %s names no run of positions today",
                 GUAM_WMO)
        return [], None
    return runs, issued


# ---------------------------------------------------------------------------
# The belt where no desk analyzes it
# ---------------------------------------------------------------------------
# The boxes weather_maps.locate_itcz is run over, in the GFS's own 0-360
# longitude frame (a box past 360 wraps the seam and is rolled into a
# monotonic sub-mesh before it is handed over).
#
# THEY DO NOT OVERLAP TAFB. AXNT20 owns the Atlantic from the Equator to 31N
# out to the African coast; AXPZ20 owns the East Pacific east of 140W. Draw a
# detected line through either and the reader gets two lines for one belt and
# no way to tell which is which -- so the detector starts where the desks
# stop, at 140W in the Pacific and below the equator everywhere.
#
# The one exception is WFO Guam's 130E-180, and it is deliberate: the west
# Pacific box runs straight over it, because the detected axis there is what
# Guam's few positions are drawn along (draw_on_field), and yield_to_desk
# then takes the detected line out of Guam's domain on any day Guam wrote
# the trough in positions. On a day it did not, the box keeps the ground.
#
# The boxes are also basin-shaped rather than one 300-degree band, because
# locate_itcz carries its axis edge to edge of the frame it is given
# (ITCZ_SPAN_FRAME): one global call would run a single line through the
# Maritime Continent and out the other side, which is not what a monsoon
# trough and an ITCZ two basins apart are.
#
# No SOUTH ATLANTIC box. The Atlantic belt stays on TAFB's side of the equator
# nearly all year, and the feature that does live there -- the South Atlantic
# Convergence Zone -- is a steeply tilted band off Brazil that this detector's
# own ITCZ_MAX_TILT gate exists to reject. A box that reliably finds nothing
# is a box that teaches the reader nothing.
DETECTOR_BOXES = (
    ("north indian",  (40.0, 105.0, 0.0, 25.0)),
    ("west pacific",  (105.0, 220.0, 0.0, 25.0)),
    ("south indian",  (40.0, 120.0, -25.0, 0.0)),
    ("south pacific", (145.0, 240.0, -25.0, 0.0)),
)
# What the boxes above are the complement OF: TAFB's two domains, in signed
# longitude, straight out of the discussions' own opening sentences --
#
#   AXNT20  "...Atlantic Ocean to the African coast from the Equator to 31N"
#   AXPZ20  "...from 03.4S to 30N, east of 120W ... and from the Equator to
#            30N, between 120W and 140W"
#
# -- which is why the East Pacific needs two rectangles: south of the equator
# the desk only claims east of 120W, and the strip between 120W and 140W
# below the line is a gap the detector is meant to fill.
#
# Held here so test_sfc_analysis can pin the non-overlap. Widen a detector box
# without meaning to and the test says so, rather than a reader discovering it
# as two magenta lines through one ITCZ.
TAFB_DOMAINS = (
    ("atlantic", (-100.0, 20.0, 0.0, 31.0)),
    ("epac south of the line", (-120.0, -75.0, -3.4, 0.0)),
    ("epac", (-140.0, -75.0, 0.0, 30.0)),
)
# Where the FRONTS are detected: the complement of the coded bulletin, which
# runs 180W to Greenwich, the equator to the pole. So: everything east of
# Greenwich in the north, and the whole southern hemisphere -- where, it
# turned out, nobody publishes a surface analysis as anything but a picture
# (DWD, JMA, the Met Office and BoM all ship PNGs and radiofax; the NWS API
# carries exactly one coded analysis and it is KWBC's). The southern boxes
# stop at 10S and the northern start at 10N: forecast_maps refuses fronts
# equatorward of FRONT_LAT_MIN anyway, and the belt there is the ITCZ
# layer's. Same 0-360 frame and the same seam handling as DETECTOR_BOXES.
FRONT_BOXES = (
    ("europe & africa",     (0.0, 90.0, 10.0, 80.0)),
    ("asia & west pacific", (90.0, 180.0, 10.0, 80.0)),
    ("south atlantic",      (280.0, 380.0, -70.0, -10.0)),
    ("south indian",        (20.0, 100.0, -70.0, -10.0)),
    ("australia",           (100.0, 180.0, -70.0, -10.0)),
    ("south pacific",       (180.0, 280.0, -70.0, -10.0)),
)
# forecast_maps' words for a front, translated to the bulletin's, so the
# viewer draws a detected stationary front with the same pips it gives an
# analyzed STNRY.
FRONT_KIND_WIRE = {"cold": "cold", "warm": "warm", "stationary": "stnry",
                   "occluded": "ocfnt"}
# NOMADS' GRIB filter, which is the cheapest global 850 hPa u/v there is:
# two fields on the 0.25 deg grid, about 1.9 MB and under two seconds. The
# suite's usual road for GFS is UCAR's THREDDS NCSS, and it is the wrong one
# here -- a global isobaric subset through NCSS is an order of magnitude more
# bytes for a field this layer smooths at sigma 5 anyway.
#
# 0.25 deg and not the 1 deg file, deliberately: ITCZ_SMOOTH_SIG is in GRID
# CELLS, and every threshold in locate_itcz was tuned against the quarter-
# degree meshes the sector charts feed it. On a 1 deg grid the same sigma is
# a five-degree smear, and the detector would be answering a different
# question than the one its tests pin.
GFS_FILTER = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
GFS_CYCLES_BACK = 4          # how far back to look for a posted f000
ITCZ_LEVEL_HPA = 850


def _gfs_fields(timeout=60, now=None):
    """One global GFS 0.25 deg analysis: u, v, T and RH at 850 hPa and the
    mean-sea-level pressure -- everything BOTH detectors read, in one
    request of about 4.6 MB.

    Returns {"lon", "lat", "u", "v", "t", "rh", "prmsl", "valid"} or None;
    lat is the GFS's own north-to-south order, which both detectors accept.
    The newest posted cycle wins: NOMADS puts f000 up within a few hours of
    run time, so this walks back six hours at a time until a file that
    actually starts with "GRIB" comes back -- an unposted run answers with
    a short HTML notice on a 200, which would otherwise reach cfgrib as a
    corrupt file.
    """
    import numpy as np
    import tempfile
    import xarray as xr
    at = (now or datetime.now(timezone.utc)).replace(
        minute=0, second=0, microsecond=0)
    at -= timedelta(hours=at.hour % 6)
    for _ in range(GFS_CYCLES_BACK):
        params = {
            "dir": f"/gfs.{at:%Y%m%d}/{at:%H}/atmos",
            "file": f"gfs.t{at:%H}z.pgrb2.0p25.f000",
            "var_UGRD": "on", "var_VGRD": "on", "var_TMP": "on",
            "var_RH": "on", "var_PRMSL": "on",
            # ...and the SURFACE pressure, which is not a field either
            # detector plots. It is the only honest way to ask whether the
            # 850 hPa level this whole layer reads is above ground: where
            # the surface is below 850 hPa the model's 850 T is a lapse-rate
            # extrapolation into rock, and its gradient at the edge of an ice
            # sheet or a plateau is a standing thermal step with genuinely
            # cyclonic shear over it -- which is how a 1219 km line along the
            # Wilkes Land coast shipped as a stationary front. Costs 833 kB
            # on the same single request; see detect_fronts for the mask.
            "var_PRES": "on",
            f"lev_{ITCZ_LEVEL_HPA}_mb": "on", "lev_mean_sea_level": "on",
            "lev_surface": "on",
            # ...and the UPPER AIR the front detector's scored mode reads
            # (forecast_maps FRONT_SCORE_COEF): the 300 mb jet, the 500 mb
            # temperature its classes need, and the +/-2 PVU surfaces --
            # the dynamic tropopause. About 10 MB more on the same request.
            "var_HGT": "on", "lev_300_mb": "on", "lev_500_mb": "on",
            "lev_PV=2e-06_(Km^2/kg/s)_surface": "on",
            "lev_PV=-2e-06_(Km^2/kg/s)_surface": "on",
        }
        try:
            r = requests.get(GFS_FILTER, params=params, timeout=timeout,
                             headers={"User-Agent": _UA})
            body = r.content if r.status_code == 200 else b""
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: GFS %s fetch failed (%s)", at, e)
            body = b""
        if not body.startswith(b"GRIB"):
            at -= timedelta(hours=6)
            continue
        tmp = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".grb2",
                                             delete=False) as fh:
                fh.write(body)
                tmp = fh.name
            # indexpath off: cfgrib writes a .idx beside the file otherwise,
            # and this file is a temporary nobody will read twice. Two
            # opens, because cfgrib refuses to put an isobaric level and a
            # mean-sea-level field in one dataset.
            iso = xr.open_dataset(tmp, engine="cfgrib", backend_kwargs={
                "indexpath": "",
                "filter_by_keys": {"typeOfLevel": "isobaricInhPa",
                                   "level": ITCZ_LEVEL_HPA}})
            msl = xr.open_dataset(tmp, engine="cfgrib", backend_kwargs={
                "indexpath": "",
                "filter_by_keys": {"typeOfLevel": "meanSea"}})
            # ...and a third, for the same reason there is a second: the
            # surface is its own typeOfLevel.
            sfc = xr.open_dataset(tmp, engine="cfgrib", backend_kwargs={
                "indexpath": "",
                "filter_by_keys": {"typeOfLevel": "surface",
                                   "shortName": "sp"}})
            f64 = lambda a: np.asarray(a, dtype="float64")   # noqa: E731
            out = {"lon": f64(iso.longitude.values),
                   "lat": f64(iso.latitude.values),
                   "u": f64(iso["u"].values), "v": f64(iso["v"].values),
                   "t": f64(iso["t"].values), "rh": f64(iso["r"].values),
                   "prmsl": f64(msl["prmsl"].values) / 100.0,   # Pa -> hPa
                   "sfcp": f64(sfc["sp"].values) / 100.0,       # Pa -> hPa
                   "valid": at}
            iso.close()
            msl.close()
            sfc.close()
            out.update(_upper_fields(tmp, xr, f64))
            return out
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: GFS %s would not decode (%s)",
                        at, e)
            at -= timedelta(hours=6)
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
    log.warning("surface analysis: no posted GFS 850 hPa analysis in the "
                "last %d cycles", GFS_CYCLES_BACK)
    return None


def _upper_fields(path, xr, f64):
    """The scored front detector's upper air off the same GRIB: u/v/z at
    300 mb, T at 500, and the 2 PVU potential temperature (the +2 PVU
    surface in the NH, the -2 in the SH). {} on anything missing -- the
    detector then runs exactly as it did before it had any of this.

    cfgrib decodes the PV level's sign bit as a huge positive number
    (-2e-6 arrives as 2147485648 against +2e-6's 2000), so the negative
    surface is whichever value is the larger or actually negative."""
    import numpy as np
    out = {}
    try:
        def lev(p, *names):
            ds = xr.open_dataset(path, engine="cfgrib", backend_kwargs={
                "indexpath": "", "filter_by_keys": {
                    "typeOfLevel": "isobaricInhPa", "level": p}})
            try:
                return [f64(ds[n].values) for n in names]
            finally:
                ds.close()
        out["u300"], out["v300"], out["gh300"] = lev(300, "u", "v", "gh")
        (out["t500"],) = lev(500, "t")
        pv = xr.open_dataset(path, engine="cfgrib", backend_kwargs={
            "indexpath": "", "filter_by_keys": {
                "typeOfLevel": "potentialVorticity"}})
        try:
            code = np.asarray(pv["potentialVorticity"].values, dtype="float64")
            k_sh = int(np.argmax(np.where(code < 0, np.inf, code)))
            k_nh = 1 - k_sh
            with np.errstate(invalid="ignore", divide="ignore"):
                th = f64(pv["t"].values) * (1e5 / f64(pv["pres"].values)) ** 0.2854
            lat = f64(pv.latitude.values)
            out["theta_dt"] = np.where(lat[:, None] >= 0.0, th[k_nh], th[k_sh])
        finally:
            pv.close()
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: no upper air for the front score "
                    "(%s); the detector runs on its own gates", e)
        return {}
    return out


def _polar_jet_axes(got):
    """The polar-front jet's axes on this analysis, as (N, 2) lon/lat points
    (0-360), for the front detector's scored mode -- or None.

    The engine's own jet analysis (weather_maps.jet_core_analysis and the
    crest tracer) on the world grid, classes off the dynamic tropopause,
    keeping the PFJ and superposed runs whose ground stands under a POLAR
    tropopause: the curvature gate files a cyclonic tropical segment as PFJ
    too, and that is no polar front's jet. The engine's extent is borrowed
    for the call and put back."""
    import numpy as np
    need = ("u300", "v300", "gh300", "t500", "theta_dt")
    if any(got.get(k) is None for k in need):
        return None
    try:
        import io
        import contextlib
        import cartopy.crs as ccrs
        from matplotlib.figure import Figure
        import weather_maps as wm
        lon1, lat1 = np.asarray(got["lon"]), np.asarray(got["lat"])
        order = np.argsort(((lon1 + 180.0) % 360.0) - 180.0)
        flip = lat1[0] > lat1[-1]

        def world(a):
            a = np.asarray(a, dtype="float64")
            return (a[::-1] if flip else a)[:, order]
        gx, gy = np.meshgrid((((lon1 + 180.0) % 360.0) - 180.0)[order],
                             lat1[::-1] if flip else lat1)
        th = world(got["theta_dt"])
        saved = list(wm.EXTENT)
        wm.EXTENT[:] = [-180.0, 180.0, -89.5, 89.5]
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                jca = wm.jet_core_analysis(
                    gx, gy, world(got["gh300"]), world(got["u300"]),
                    world(got["v300"]), world(got["t500"]), 30000,
                    theta_dt=th, valid_dt=got.get("valid"))
                ax = Figure().add_subplot(1, 1, 1,
                                          projection=ccrs.PlateCarree())
                traced = wm.trace_jet_axes(ax, gx, gy, jca, list(wm.EXTENT))
        finally:
            wm.EXTENT[:] = saved
        ths = jca.get("theta_dt")
        pts = []
        for t in traced:
            for run in t["runs"]:
                if run["cls"] not in ("PFJ", "SUP"):
                    continue
                for x, y in run["pts"]:
                    i = int(np.clip(np.argmin(np.abs(gy[:, 0] - y)), 0,
                                    gy.shape[0] - 1))
                    j = int(np.argmin(np.abs(gx[0, :] - x)))
                    if ths is None or not np.isfinite(ths[i, j]) \
                            or ths[i, j] < wm.STJ_THETA_DT_MIN_K:
                        pts.append((x % 360.0, y))
        return np.asarray(pts, dtype="float64") if pts else None
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: jet axes unavailable for the front "
                    "score (%s)", e)
        return None


def _gfs_850(timeout=60, now=None):
    """The ITCZ detector's mesh, (lon1d, lat1d, u, v, valid) -- the same
    fetch as _gfs_fields, in the shape locate_itcz's caller was written to.
    Kept as the seam the ITCZ tests drive."""
    got = _gfs_fields(timeout=timeout, now=now)
    if got is None:
        return None
    return got["lon"], got["lat"], got["u"], got["v"], got["valid"]


def _cut(lon1d, lat1d, box, fields, pad=1.0):
    """The global grid cut to one box as a MONOTONIC lon/lat mesh, plus each
    of `fields` cut the same way. See _submesh for why monotonic matters."""
    import numpy as np
    w, e, s, n = box
    if e <= 360.0:
        cols = np.where((lon1d >= w - pad) & (lon1d <= e + pad))[0]
        lons = lon1d[cols]
    else:
        cols = np.r_[np.where(lon1d >= w - pad)[0],
                     np.where(lon1d <= e - 360.0 + pad)[0]]
        lons = lon1d[cols].copy()
        lons[lons < w - pad] += 360.0
    rows = np.where((lat1d >= s - pad) & (lat1d <= n + pad))[0]
    if cols.size < 8 or rows.size < 8:
        return None
    lon2d, lat2d = np.meshgrid(lons, lat1d[rows])
    ix = np.ix_(rows, cols)
    return (lon2d, lat2d) + tuple(f[ix] for f in fields)


def _submesh(lon1d, lat1d, u, v, box, pad=1.0):
    """The global grid cut to one box, as a MONOTONIC lon/lat mesh.

    Monotonic matters: locate_itcz walks the mesh one meridian at a time and
    spans its axis between the frame's first and last longitude, so a box
    that straddles the 0/360 seam has to be rolled into a continuous frame
    (310..375, say) rather than handed over as two ends of an array. The
    extent it is given is in that same frame, which also keeps it out of
    locate_itcz's own signed-frame wrap -- every box here starts positive.
    """
    import numpy as np
    w, e, s, n = box
    if e <= 360.0:
        cols = np.where((lon1d >= w - pad) & (lon1d <= e + pad))[0]
        lons = lon1d[cols]
    else:
        cols = np.r_[np.where(lon1d >= w - pad)[0],
                     np.where(lon1d <= e - 360.0 + pad)[0]]
        lons = lon1d[cols].copy()
        lons[lons < w - pad] += 360.0
    rows = np.where((lat1d >= s - pad) & (lat1d <= n + pad))[0]
    if cols.size < 8 or rows.size < 8:
        return None
    lon2d, lat2d = np.meshgrid(lons, lat1d[rows])
    return lon2d, lat2d, u[np.ix_(rows, cols)], v[np.ix_(rows, cols)]


def _wrap_runs(xs, ys, tol=0.02):
    """One detected axis as wire polylines in -180..180, CUT AT THE DATELINE.

    The Pacific box runs 105E to 140W, so its axis crosses the antimeridian
    -- and a single polyline that jumps from 179.9 to -179.9 draws correctly
    on the sphere and runs off the edge of the flat map. Two runs draw
    correctly on both. Thinned on the way out at the same 0.02 deg the
    hazards and the contour tracer use: about two kilometres, under a pixel
    at any zoom this page reaches.
    """
    import numpy as np
    xw = ((np.asarray(xs, dtype="float64") + 180.0) % 360.0) - 180.0
    yw = np.asarray(ys, dtype="float64")
    runs, start = [], 0
    # Each cut ENDS the western piece and STARTS the eastern one on the
    # antimeridian itself, at the latitude the segment it cut crosses it.
    # Cut between two vertices and no more, the segment that spanned the
    # line was simply lost: the west Pacific belt broke 27 km short of
    # 180 on every analysis, and a warm front off New Zealand stopped 63 km
    # short and restarted on the far side.
    head, tail = {}, {}
    for i in range(1, xw.size):
        step = xw[i] - xw[i - 1]
        if abs(step) > 180.0:
            east = step < 0.0             # 179.8 -> -179.5 travels east
            edge = 180.0 if east else -180.0
            reach = step + 360.0 if east else step - 360.0
            t = (edge - xw[i - 1]) / reach if reach else 0.0
            lat = float(yw[i - 1] + t * (yw[i] - yw[i - 1]))
            tail[len(runs)] = [edge, round(lat, 2)]
            head[len(runs) + 1] = [-edge, round(lat, 2)]
            runs.append((start, i))
            start = i
    runs.append((start, xw.size))
    out = []
    for k, (a, b) in enumerate(runs):
        pts = [[round(float(x), 2), round(float(y), 2)]
               for x, y in zip(xw[a:b], yw[a:b])]
        pts = ([head[k]] if k in head else []) + pts \
            + ([tail[k]] if k in tail else [])
        # Straight decimation by distance, kept simple: the detector already
        # hands back at most ~300 vertices per axis (its own `step`), and
        # the line it draws is smooth by construction (gaussian_filter1d at
        # ITCZ_SPAN_SMOOTH_DEG), so there is no kink here for a
        # Douglas-Peucker to be protecting.
        keep = []
        for p in pts:
            if not keep or abs(p[0] - keep[-1][0]) > tol \
                    or abs(p[1] - keep[-1][1]) > tol:
                keep.append(p)
        # ...but a run cut at the dateline has to END on it, so a vertex
        # the thinning would drop there moves onto the line instead
        if k in tail and keep and keep[-1] != tail[k]:
            if len(keep) >= 2:
                keep[-1] = tail[k]
            else:
                keep.append(tail[k])
        if len(keep) >= 2:
            out.append(keep)
    return out


# How much mesh either side of an analyzed run the fit is handed. The fit
# only ever searches ITCZ_FIT_WINDOW_DEG of latitude around the desk's own
# line, but the SCORE it searches is scaled by the upper quartile of the
# trough signal in the cut -- so the cut has to be big enough to contain a
# representative piece of the belt, not just the strip the line sits in.
BELT_FIT_PAD_DEG = 6.0


def _belt_cut(mesh, pts, pad=BELT_FIT_PAD_DEG):
    """The global grid around one analyzed run, in the SIGNED longitude frame
    the desks write positions in. Returns (lon2d, lat2d, u, v) or None."""
    import numpy as np
    lon1d = ((np.asarray(mesh["lon"], dtype="float64") + 180.0) % 360.0) - 180.0
    lat1d = np.asarray(mesh["lat"], dtype="float64")
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    # A run that spans more than half the planet is one written across the
    # antimeridian, and the signed frame cannot hold it as one piece. TAFB
    # never writes one -- both their basins are east of the dateline -- so
    # this is a guard, not a case: the desk's own line stands.
    if max(xs) - min(xs) > 180.0:
        return None
    order = np.argsort(lon1d)
    cols = order[(lon1d[order] >= min(xs) - pad)
                 & (lon1d[order] <= max(xs) + pad)]
    rows = np.flatnonzero((lat1d >= min(ys) - pad) & (lat1d <= max(ys) + pad))
    if cols.size < 8 or rows.size < 8:
        return None
    lon2d, lat2d = np.meshgrid(lon1d[cols], lat1d[rows])
    ix = np.ix_(rows, cols)
    return lon2d, lat2d, mesh["u"][ix], mesh["v"][ix]


def fit_belts(runs, mesh):
    """The ANALYZED belt runs, drawn at the wind field's resolution between
    the positions TAFB stated, rather than ruled straight between them.

    A discussion carries the ITCZ as a handful of coordinates because a
    teletype bulletin cannot carry a curve -- "the monsoon trough enters the
    Atlantic near 20N17W, and continues southwestward to 10N32W" is two
    points for fifteen degrees of belt. The chart the same desk draws from
    the same analysis is a curve, and a reader zoomed into the Caribbean on a
    globe is being shown a ruled line where the real thing bows around a
    wave.

    So every stated position is kept EXACTLY and the stretch between each
    pair is drawn where the 850 hPa trough signal actually runs, inside a
    window that shuts at both ends (weather_maps.fit_itcz_to_field). The run
    keeps its own `pts` if anything at all is off -- no mesh, a seam, a leg
    the mesh does not cover -- and the fitted ones carry `anchors` (what the
    desk wrote) and `fit` (what shaped the rest), so the viewer can draw the
    bare analysis when the reader asks for it and say which is which.
    """
    try:
        import weather_maps as wm
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: the belt fit needs weather_maps (%s)",
                    e)
        return list(runs)
    out, done = [], 0
    for z in runs:
        pts = z.get("pts") or []
        cut = (_belt_cut(mesh, pts)
               if z.get("src") == "tafb" and len(pts) >= 2 else None)
        fit = None
        if cut is not None:
            try:
                fit = wm.fit_itcz_to_field(pts, *cut)
            except Exception as e:                             # noqa: BLE001
                log.warning("surface analysis: the belt fit failed over %s "
                            "(%s)", z.get("basin", "?"), e)
        if not fit:
            out.append(z)
            continue
        out.append({**z, "pts": fit, "anchors": pts, "fit": "gfs"})
        done += 1
    if done:
        log.info("surface analysis: %d analyzed belt run(s) fitted to the "
                 "field between their stated positions", done)
    return out


# --- One belt, whatever the boxes are shaped like -------------------------
# The detector boxes are CUT AT THE EQUATOR because TAFB's domain is: the desk
# claims the east Pacific out to 140W north of the line and only to 120W south
# of it, so a box running 25S to 25N either overlaps them or leaves a gap. The
# split is a fact about the desk's paperwork, and it is not a licence to draw
# two belts.
#
# The ITCZ is ONE line. A northern and a southern axis claiming the same
# meridians are two readings of one feature -- the belt sits north of the
# equator over the Indian Ocean in September and south of it in January, and a
# map that draws both is saying it does not know which. So where two detected
# axes straddle the equator and share more than ITCZ_LON_OVERLAP of the
# shorter one's longitude span, the one carrying more trough stays and the
# other goes. Same threshold locate_itcz de-forks with inside one box, for the
# same reason, and the SEASON decides rather than the hemisphere.
#
# Detector against detector only. A desk's line is not weighed against a
# model's here: the boxes exist precisely so the two never claim the same
# ground, and a TAFB line north of the equator is not evidence about the
# southern hemisphere, which is ground TAFB does not analyze at all.


def _nearest(axis, vals):
    """Index of the nearest cell on a monotonic 1-D axis, for each value."""
    import numpy as np
    order = np.argsort(axis)
    srt = np.asarray(axis)[order]
    i = np.clip(np.searchsorted(srt, vals), 1, srt.size - 1)
    i = np.where(np.abs(srt[i] - vals) <= np.abs(vals - srt[i - 1]), i, i - 1)
    return order[i]


def _axis_weight(xs, ys, lon1d, lat1d, score):
    """The mean trough signal under one axis. Nearest cell, no interpolation:
    the score field is smoothed at ITCZ_SMOOTH_SIG (a degree and a quarter)
    and an eighth of a degree of lookup error is far inside that."""
    import numpy as np
    vals = score[_nearest(lat1d, np.asarray(ys, dtype="float64")),
                 _nearest(lon1d, np.asarray(xs, dtype="float64") % 360.0)]
    vals = vals[np.isfinite(vals)]
    return float(vals.mean()) if vals.size else 0.0


def _one_belt(found, wm):
    """The detected axes, minus the ones that are another axis seen from the
    other side of the equator. Strongest first, so what survives a straddle
    is the belt the season actually put there."""
    import numpy as np
    kept = []
    for a in sorted(found, key=lambda f: -f["weight"]):
        lo, hi = float(a["xs"].min()), float(a["xs"].max())
        span = max(hi - lo, 1e-6)
        twin = None
        for k in kept:
            if np.sign(np.mean(a["ys"])) == np.sign(np.mean(k["ys"])):
                continue                     # same side: locate_itcz's job
            klo, khi = float(k["xs"].min()), float(k["xs"].max())
            ov = min(hi, khi) - max(lo, klo)
            if ov > 0 and ov / min(span, max(khi - klo, 1e-6)) \
                    > wm.ITCZ_LON_OVERLAP:
                twin = k
                break
        if twin is None:
            kept.append(a)
        else:
            log.info("surface analysis: the %s axis is the %s belt seen from "
                     "the other side of the equator (%.2f vs %.2f of trough) "
                     "-- one line", a["basin"], twin["basin"], a["weight"],
                     twin["weight"])
    return kept


def detect_itcz(timeout=60, boxes=DETECTOR_BOXES, mesh=None):
    """The convergence belt where no desk publishes one, as wire runs.

    Returns (runs, valid). `mesh` takes an already-fetched
    (lon1d, lat1d, u, v, valid) tuple, which is how the tests drive this
    without the network.

    One belt per stretch of the world: the boxes are split at the equator to
    stay off TAFB's ground, and two axes that straddle it over the same
    meridians are one feature read twice, so only the one carrying more
    trough is drawn (see _one_belt).

    weather_maps is imported HERE and not at module scope: it carries
    cartopy and the whole plotting stack, and a caller that wants the fronts
    and the waves must not pay for it.
    """
    got = mesh if mesh is not None else _gfs_850(timeout=timeout)
    if got is None:
        return [], None
    lon1d, lat1d, u, v, valid = got
    try:
        import weather_maps as wm
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: the ITCZ detector needs "
                    "weather_maps (%s)", e)
        return [], None
    import numpy as np
    found = []
    for basin, box in boxes:
        cut = _submesh(lon1d, lat1d, u, v, box)
        if cut is None:
            continue
        try:
            axes = wm.locate_itcz(cut[0], cut[1], cut[2], cut[3],
                                  extent=list(box))
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: ITCZ detector failed over %s "
                        "(%s)", basin, e)
            continue
        for xs, ys in axes or []:
            found.append({"basin": basin, "xs": np.asarray(xs, dtype=float),
                          "ys": np.asarray(ys, dtype=float), "weight": 0.0})
    if len(found) > 1:
        # weighed on ONE score field, computed over the whole mesh: two axes
        # from two boxes have to be comparable, and a per-box scaling would
        # be two different rulers
        try:
            lon2d, lat2d = np.meshgrid(lon1d, lat1d)
            score = wm.trough_score(lon2d, lat2d, u, v)
            for a in found:
                a["weight"] = _axis_weight(a["xs"], a["ys"], lon1d, lat1d,
                                           score)
            found = _one_belt(found, wm)
        except Exception as e:                                 # noqa: BLE001
            # a belt too many is a worse map than a belt unweighed, but it is
            # not a reason to ship no belt at all
            log.warning("surface analysis: the belts could not be weighed "
                        "against each other (%s)", e)
    out = []
    for a in found:
        for pts in _wrap_runs(a["xs"], a["ys"]):
            # kind stays "itcz": the detector cannot tell a monsoon trough
            # from an ITCZ and weather_maps' own label says so ("ITCZ /
            # MONSOON TROUGH"). What it CAN say is where the line came from,
            # and that is what `src` carries.
            out.append({"kind": "itcz", "pts": pts, "basin": a["basin"],
                        "src": "gfs"})
    log.info("surface analysis: detector drew %d belt run(s) over %d basins",
             len(out), len(boxes))
    return out, valid


# --- Where two runs of one belt meet at a box edge ------------------------
# The boxes are drawn around paperwork -- TAFB's AOR stops at 140W, and the
# detector's north Indian and west Pacific boxes split at 105E -- and the belt
# does not stop at either. Each side is analyzed on its own, so each arrives
# at the edge at its own latitude: over twelve GFS analyses 22-27 Sep 2026
# the west Pacific axis met TAFB's 140W endpoint a mean 2.2 deg off (north of
# it seven times in eight, because TAFB carries the trough INTO its boundary
# low and the u=0 line passes north of the centre), and the two detector
# boxes met over Indochina up to 5.6 deg apart. On the globe that is a belt
# with a step in it at exactly the meridian a desk's paperwork changes hands.
#
# So the ends are joined, and who moves is the same rule as everywhere else
# in this module: a desk's stated position stands and the detected line bends
# onto it; two detected lines meet halfway. The bend is a cosine taper long
# enough that the line never climbs faster than SEAM_TAPER_SLOPE -- the same
# drift weather_maps.ITCZ_SPAN_SLOPE lets the frame span wander -- so it reads
# as the belt changing latitude and not as a kink. Two ends further apart
# than SEAM_JOIN_MAX_DEG are left apart: that is two features, and a line
# bent six degrees to meet the other is a line nobody analyzed.
SEAM_REACH_DEG = 2.5        # two run ends this close in longitude share a seam
SEAM_JOIN_MAX_DEG = 6.0     # ...and are joined if this close in latitude
SEAM_TAPER_MIN_DEG = 6.0    # the shortest stretch a bend is spread over
SEAM_TAPER_SLOPE = 0.5      # deg lat per deg lon the bend may climb at most


def _run_ends(pts):
    """(west index, east index) of a lat(lon) run, whichever way it is
    written -- TAFB writes its runs westward, the detector eastward."""
    return (0, len(pts) - 1) if pts[0][0] <= pts[-1][0] \
        else (len(pts) - 1, 0)


def _bend_end(pts, end, lat):
    """`pts` with its `end` (index 0 or -1) moved to `lat`, the move spread
    back along the run over a cosine taper, as a new list."""
    import math
    ex, ey = pts[end]
    shift = lat - ey
    span = max(SEAM_TAPER_MIN_DEG,
               0.5 * math.pi * abs(shift) / SEAM_TAPER_SLOPE)
    out = []
    for x, y in pts:
        d = abs(x - ex)
        w = 0.5 * (1.0 + math.cos(math.pi * d / span)) if d < span else 0.0
        out.append([x, round(y + shift * w, 2)])
    return out


def _end_choices(z, side):
    """The vertex indices a run may be joined at on its `side` ("w"/"e").
    A detected run: its own end. A desk's: every vertex on its extreme
    meridian -- Guam's 27 Sep trough "enters ... at 20N130E ... through a col
    at 18N132E ... then continues to 13N130E", and the belt coming in from
    the west joins it at 13N, not at the col branch's 20N."""
    w, e = _run_ends(z["pts"])
    if z.get("src") == "gfs":
        return [w if side == "w" else e]
    xs = [p[0] for p in z["pts"]]
    edge = min(xs) if side == "w" else max(xs)
    return [k for k, x in enumerate(xs) if abs(x - edge) < 0.01]


def _east_of(ax, bx):
    """bx - ax in degrees east, across the date line when that is shorter:
    Guam's trough ends on 180 and the detected run beyond it starts on -180."""
    d = bx - ax
    return d + 360.0 if d < -180.0 else d - 360.0 if d > 180.0 else d


def join_belt_seams(runs):
    """The belt's runs, with every detected run that stops at a box edge
    joined onto the run waiting on the other side of it (see SEAM_REACH_DEG).

    A desk's run is never moved: the detected one bends onto the desk's end
    position and runs to it. Two detected runs each bend half the gap and
    meet on the seam. Desk against desk is left alone -- TAFB's own breaks
    ("it resumes south of Odalys") are the analysis, not a seam. Runs cut at
    the antimeridian already share a vertex there and never pair up here.
    """
    runs = [dict(z, pts=[list(p) for p in z.get("pts") or []]) for z in runs]
    pairs = []
    for i, a in enumerate(runs):
        if len(a["pts"]) < 2:
            continue
        for j, b in enumerate(runs):
            if i == j or len(b["pts"]) < 2:
                continue
            if a.get("src") != "gfs" and b.get("src") != "gfs":
                continue
            for ae in _end_choices(a, "e"):
                for bw in _end_choices(b, "w"):
                    (ax, ay), (bx, by) = a["pts"][ae], b["pts"][bw]
                    dx = _east_of(ax, bx)
                    if -0.5 <= dx <= SEAM_REACH_DEG \
                            and 0.0 < abs(by - ay) <= SEAM_JOIN_MAX_DEG:
                        pairs.append((abs(dx) + abs(by - ay), i, ae, j, bw))
    used, joined = set(), 0
    for _d, i, ae, j, bw in sorted(pairs):
        if (i, "e") in used or (j, "w") in used:
            continue
        used |= {(i, "e"), (j, "w")}
        a, b = runs[i], runs[j]
        (ax, ay), (bx, by) = a["pts"][ae], b["pts"][bw]
        a_desk, b_desk = a.get("src") != "gfs", b.get("src") != "gfs"
        if a_desk:
            meet = [ax, ay]
        elif b_desk:
            meet = [bx, by]
        else:
            meet = [round(ax + 0.5 * _east_of(ax, bx), 2),
                    round(0.5 * (ay + by), 2)]
        for z, end, desk, east_end in ((a, ae, a_desk, True),
                                       (b, bw, b_desk, False)):
            if desk:
                continue
            # the meeting point in THIS run's own longitude frame: 180 is
            # -180 to a run that starts on the far side of the date line
            ex = z["pts"][end][0]
            here = [ex + _east_of(ex, meet[0]), meet[1]]
            pts = _bend_end(z["pts"], end, meet[1])
            # ...and the detected run then reaches the meeting point itself,
            # dropping whatever of it lay past the seam
            if east_end:
                keep = [p for p in pts if p[0] < here[0]]
            else:
                keep = [p for p in pts if p[0] > here[0]]
            if end == 0:
                keep = [here] + keep
            else:
                keep = keep + [here]
            if len(keep) >= 2:
                z["pts"] = keep
        joined += 1
    if joined:
        log.info("surface analysis: %d belt seam(s) joined", joined)
    return runs


# --- A desk that writes a few positions, drawn on the model's trough -------
# WFO Guam states the trough at three to six places across fifty degrees of
# longitude, and some days at two: "enters the area near 11N130E ... passing
# over the Marianas ... to beyond the Date Line near 10N" (24 Sep 2026). The
# straight line between those two is 4 deg south of the Marianas it names,
# and fit_itcz_to_field cannot reach that far: its window is
# ITCZ_FIT_WINDOW_DEG either side of the straight line, sized for TAFB legs a
# few degrees long.
#
# So between the desk's positions the line is the DETECTED trough, bent onto
# every one of them locally (see _warp_leg): the desk's positions stand
# exactly and the model supplies the shape between them. Where the model's
# axis is more than GUAM_WARP_MAX_DEG from a position the desk wrote, it is
# on some other feature at that longitude, and that leg falls back to the fit
# and then to the desk's straight line.
#
# Scored on the six 00Z issuances 22-27 Sep 2026 against the 00Z GFS, two
# ways: drop each interior position, draw from the rest, and measure the
# miss at the one dropped; and the island passes the text names ("passes
# through Guam", "through Rota", "across the Marianas" twice). Mean miss:
#                                   held-out position   island pass
#   straight between positions          2.31 deg          1.79 deg
#   fit_itcz_to_field (TAFB's)          2.10              2.10
#   offset carried linearly             1.57              0.89
#   bent locally, bar at 3 deg          1.04              0.81
#   bent locally, bar at 4 deg          0.71              0.31
#   (the model's axis on its own        0.75              0.31)
# The model's own axis sits within 3.1 deg of every stated position on those
# days except the 27th's col branch (6.6 and 8.9 deg -- another branch
# entirely), so the bar sits in that gap; at 3 it turned away the 25th's
# 12N140E and 13N156E by a tenth of a degree each.
GUAM_WARP_MAX_DEG = 4.0


def _belt_curve(runs, basin):
    """One basin's detected belt as a single lat(lon) curve in 0-360 --
    the date-line cut _wrap_runs made, undone. (xs, ys) or None."""
    import numpy as np
    pts = [(x + 360.0 if x < 0 else x, y) for z in runs
           if z.get("src") == "gfs" and z.get("basin") == basin
           for x, y in z.get("pts") or []]
    if len(pts) < 2:
        return None
    xs, k = np.unique(np.array([p[0] for p in pts]), return_index=True)
    return xs, np.array([p[1] for p in pts])[k]


def _warp_leg(p, q, curve):
    """The detected curve between two stated positions, offset so it runs
    through both: interior vertices only, in p -> q order. None when the leg
    is short or steep (the desk's straight line stands), off the curve, or
    further from it than GUAM_WARP_MAX_DEG at either end."""
    import numpy as np
    xs, ys = curve
    (px, py), (qx, qy) = p, q
    if abs(qx - px) < 1.0 or abs(qy - py) > abs(qx - px):
        return None
    lo, hi = min(px, qx), max(px, qx)
    if lo < xs[0] - 0.5 or hi > xs[-1] + 0.5:
        return None
    dp = py - float(np.interp(px, xs, ys))
    dq = qy - float(np.interp(qx, xs, ys))
    if max(abs(dp), abs(dq)) > GUAM_WARP_MAX_DEG:
        return None
    inner = xs[(xs > lo) & (xs < hi)]
    if px > qx:
        inner = inner[::-1]
    # Each position bends the curve onto itself over a cosine taper no
    # steeper than SEAM_TAPER_SLOPE, and never past the middle of the leg,
    # so every position is met exactly and a long leg is the model's own
    # axis in between.
    half = 0.5 * (hi - lo)

    def _bend(d, dist):
        span = min(half, max(SEAM_TAPER_MIN_DEG,
                             0.5 * np.pi * abs(d) / SEAM_TAPER_SLOPE))
        return d * np.where(dist < span,
                            0.5 * (1.0 + np.cos(np.pi * dist / span)), 0.0)

    lat = (np.interp(inner, xs, ys) + _bend(dp, np.abs(inner - px))
           + _bend(dq, np.abs(inner - qx)))
    return [[round(float(x), 2), round(float(y), 2)]
            for x, y in zip(inner, lat)]


def draw_on_field(runs, detected, mesh):
    """A desk's runs of positions, each drawn leg by leg on the detected
    trough (see GUAM_WARP_MAX_DEG), falling back to fit_itcz_to_field and
    then to the straight leg. The positions ship as `anchors`; `fit` says
    the model had a hand in what lies between them."""
    try:
        import weather_maps as wm
    except Exception:                                          # noqa: BLE001
        wm = None
    out = []
    for z in runs:
        anchors = [list(p) for p in z.get("pts") or []]
        curve = _belt_curve(detected, z.get("basin"))
        cut = _belt_cut(mesh, anchors) if mesh is not None else None
        line, shaped = [anchors[0]], False
        for p, q in zip(anchors, anchors[1:]):
            leg = _warp_leg(p, q, curve) if curve is not None else None
            if leg is None and cut is not None and wm is not None:
                try:
                    fit = wm.fit_itcz_to_field([p, q], *cut)
                except Exception:                              # noqa: BLE001
                    fit = None
                if fit and len(fit) > 2:
                    leg = [[round(float(x), 2), round(float(y), 2)]
                           for x, y in fit[1:-1]]
            shaped = shaped or bool(leg)
            line += (leg or []) + [q]
        out.append({**z, "pts": line, "anchors": anchors,
                    **({"fit": "gfs"} if shaped else {})})
    return out


def yield_to_desk(runs, domain):
    """The detected runs with every vertex inside a desk's `domain` (0-360
    box) taken out, split where it was cut -- the ground is the desk's once
    it has analyzed it, and join_belt_seams then carries what is left onto
    the desk's own ends."""
    w, e, s, n = domain
    out = []
    for z in runs:
        if z.get("src") != "gfs":
            out.append(z)
            continue
        piece = []
        for x, y in z.get("pts") or []:
            if w <= (x + 360.0 if x < 0 else x) <= e and s <= y <= n:
                if len(piece) >= 2:
                    out.append({**z, "pts": piece})
                piece = []
            else:
                piece.append([x, y])
        if len(piece) >= 2:
            out.append({**z, "pts": piece})
    return out


# How far a front box reaches over its neighbour before the detector sees it.
# Sized from what has to clear the cut, not calibrated: the pair of
# FRONT_EDGE_DEG masks that meet at a seam is 1.4 deg, forecast_maps smooths
# the 850 fields at 0.8 deg (FRONT_SMOOTH_SIGMA rescaled), and 4 deg puts the
# join comfortably outside both.
FRONT_SEAM_OVERLAP_DEG = 4.0
# Two runs lying within this of each other, vertex for vertex, are one front
# seen twice -- the safety net behind _owns. A JUDGMENT CALL: on the 14 Sep
# 2026 06Z analysis the count of such pairs was zero both before and after the
# boxes were widened, so nothing here has been calibrated against a case that
# actually fired. It is deliberately tight, because two fronts genuinely half
# a degree apart do happen in an occluding cyclone and the wrong call there is
# to delete one of them.
FRONT_TWIN_SEP_DEG = 0.6
# How close to a convergence belt a detected front may lie before it is the
# belt read a second time. The 850 hPa monsoon trough is a temperature and
# wind-shift boundary like any other, and forecast_maps' gates pass it: on
# the 16 Sep 2026 18Z analysis a 1972 km "stationary front" lay along the
# GFS north indian belt over the Arabian Sea at a median 0.58 deg, and on
# 14 Sep 12Z the same trough at 1.47 deg. A JUDGMENT CALL sized off those
# two: a real front runs poleward of the belt, not along it.
FRONT_BELT_SEP_DEG = 1.5
# The latitude a closed low has to be poleward of before it can anchor a
# detected front. forecast_maps keeps a front only if one end lies within
# FRONT_LOW_ANCHOR_KM of a closed low below 1008 hPa, and the subtropical
# HEAT lows pass that test all summer: on the three analyses measured for
# this (14 Sep 12Z, 16 Sep 18Z, 17 Sep 00Z 2026) the fronts anchored ONLY by
# lows equatorward of 25 deg were a warm front along the Sahel at 14N, a
# stationary one across Libya at 26N and a cold one down the Angolan coast
# at 16S -- heat troughs every one, anchored by Sahel, Sudan and Angola
# lows of 1006-1008 hPa -- and no front anchored by a poleward low was
# lost. Depth does not tell them apart (the Sahel low stood 4.2 hPa below
# its 500 km ring, a deeper mark than several Southern Ocean cyclones), so
# the test is where the low is. A tropical cyclone has no fronts either.
FRONT_ANCHOR_LAT_MIN = 25.0


def _abuts(a, b):
    """Do boxes a and b share a longitude edge AND overlap in latitude?
    Longitudes are compared modulo 360, because the southern boxes run
    20E eastward all the way round to 20E again (as 380)."""
    aw, ae, as_, an = a
    bw, be, bs, bn = b
    if min(an, bn) <= max(as_, bs):
        return 0                                # different latitude bands
    same = lambda p, q: abs(((p - q + 180.0) % 360.0) - 180.0) < 1e-6  # noqa
    if same(aw, be):
        return -1                               # b is on a's west
    if same(ae, bw):
        return +1                               # b is on a's east
    return 0


def _widen(box, boxes, pad=FRONT_SEAM_OVERLAP_DEG):
    """`box` reaching over each neighbour that actually abuts it.

    Only over a neighbour: an edge with nothing beyond it is a real edge of
    the analyzed world -- Greenwich and 180 in the north are the coded
    bulletin's own boundary, and widening across one would put a detected
    front beside an analyst's, which is the thing the box layout exists to
    prevent.
    """
    w, e, s, n = box
    sides = {_abuts(box, other) for name, other in boxes if other != box}
    return (w - pad if -1 in sides else w,
            e + pad if +1 in sides else e, s, n)


def _owns(box, wide, xs, ys):
    """Does this run belong to `box` rather than to the neighbour it was
    detected over? Decided on the run's arc-length MIDDLE, in the widened
    frame the detector answered in, so exactly one box claims each run."""
    import numpy as np
    x = np.asarray(xs, dtype="float64")
    y = np.asarray(ys, dtype="float64")
    if x.size < 2:
        return False
    d = np.concatenate([[0.0], np.cumsum(np.hypot(
        np.diff(x) * np.cos(np.radians(y[:-1])), np.diff(y)))])
    mx = float(np.interp(d[-1] / 2.0, d, x))
    w, e = box[0], box[1]
    # back into the widened frame the detector worked in, then compare
    off = round((wide[0] - mx) / 360.0) * 360.0
    mx += off
    return w <= mx < e


def _drop_seam_twins(runs, tol=FRONT_TWIN_SEP_DEG):
    """A safety net behind _owns: two runs from adjacent boxes lying on top
    of each other are one front, and the one with more vertices saw more of
    it -- the wire is thinned at a fixed 0.02 deg, so vertex count is arc
    length here. Cheap at this count (tens of runs) and silent when there is
    nothing to do, which is what it was on the analysis it was written for."""
    import numpy as np

    def arr(r):
        return np.asarray(r["pts"], dtype="float64")

    def near(a, b):
        dx = ((a[:, None, 0] - b[None, :, 0] + 180.0) % 360.0) - 180.0
        dx *= np.cos(np.radians(a[:, None, 1]))
        dy = a[:, None, 1] - b[None, :, 1]
        return float(np.median(np.min(np.hypot(dx, dy), axis=1)))

    order = sorted(range(len(runs)),
                   key=lambda i: -len(runs[i]["pts"]))
    keep, kept = [], []
    for i in order:
        a = arr(runs[i])
        if any(near(a, b) < tol for b in kept):
            continue
        kept.append(a)
        keep.append(i)
    return [runs[i] for i in sorted(keep)]


def _trim_seam_reach(runs, tol=FRONT_TWIN_SEP_DEG):
    """Each owned run, minus the reach past its own box that a neighbour's
    run already draws.

    `runs` carry `xs`/`ys` in the widened frame their box was detected in
    and `span`, the box's declared (w, e) in that frame. The widening lets a
    box see a front whole across the seam, and _owns gives each run to one
    box -- but a front long on BOTH sides of a seam is owned twice, once by
    each box, and each copy kept its reach of up to FRONT_SEAM_OVERLAP_DEG -
    FRONT_EDGE_DEG past the seam. So ~6.6 deg of the same front was stroked
    twice with two out-of-phase pip walks, and where the boxes classified it
    differently a cold and a warm front rode the same line. _drop_seam_twins
    only drops a run that is a twin along most of its length.

    A vertex is trimmed only if it lies OUTSIDE the run's own box AND within
    `tol` of a run from another box, and only from the ends of the run
    inward: the reach into ground nobody else drew is exactly what the
    widening is for, and it stays. Where a run is trimmed it is ended on
    the box edge itself, interpolated, so the two halves meet at the seam
    instead of leaving a gap one vertex step wide."""
    import numpy as np

    def near_any(i):
        r = runs[i]
        hit = np.zeros(r["xs"].size, dtype=bool)
        for j, o in enumerate(runs):
            if j == i or o["basin"] == r["basin"]:
                continue
            dx = ((r["xs"][:, None] - o["xs"][None, :] + 180.0) % 360.0) - 180.0
            dx = dx * np.cos(np.radians(r["ys"][:, None]))
            dy = r["ys"][:, None] - o["ys"][None, :]
            hit |= np.min(np.hypot(dx, dy), axis=1) < tol
        return hit

    out = []
    for i, r in enumerate(runs):
        x, y = r["xs"], r["ys"]
        w, e = r["span"]
        inside = (x >= w) & (x <= e)
        drop = ~inside & near_any(i)
        a, b = 0, x.size
        while a < b and drop[a]:
            a += 1
        while b > a and drop[b - 1]:
            b -= 1
        if a == 0 and b == x.size:
            out.append(r)
            continue
        nx, ny = list(x[a:b]), list(y[a:b])

        def on_edge(k_out, k_in):
            """where the segment from an outside vertex to an inside one
            crosses the box edge"""
            edge = w if x[k_out] < w else e
            span = x[k_in] - x[k_out]
            t = (edge - x[k_out]) / span if span else 1.0
            return edge, y[k_out] + min(max(t, 0.0), 1.0) * (y[k_in] - y[k_out])

        if a > 0 and b > a and inside[a]:
            ex, ey = on_edge(a - 1, a)
            nx.insert(0, ex)
            ny.insert(0, ey)
        if b < x.size and b > a and inside[b - 1]:
            ex, ey = on_edge(b, b - 1)
            nx.append(ex)
            ny.append(ey)
        if len(nx) >= 2:
            out.append({**r, "xs": np.asarray(nx, dtype="float64"),
                        "ys": np.asarray(ny, dtype="float64")})
    return out


def _drop_fronts_on_belts(fronts, belts, sep=FRONT_BELT_SEP_DEG):
    """The detected fronts, minus the ones that are a convergence belt read
    a second time.

    The GFS front boxes start at 10N and 10S, and the detector belt boxes
    run to 25 degrees either side of the equator, so they share ground --
    and the monsoon trough is a thermal and wind-shift boundary the front
    gates pass. Over the Arabian Sea the globe drew the same trough twice,
    a magenta 'ITCZ (GFS)' line with a 'Stationary front' on top of it, and
    a cold front down peninsular India on the monsoon side of the trough.

    A GFS front goes when EITHER its median vertex lies within `sep` of a
    belt run (the doubled line), OR most of its vertices lie on the
    equatorward side of a belt run over the same longitudes, `sep` of
    margin included (the monsoon side of the trough, where there is no
    frontal air mass to bound). Belts of either source count; an analyst's
    front is never touched."""
    import numpy as np
    runs = [np.asarray(b["pts"], dtype="float64") for b in belts
            if len(b.get("pts") or []) >= 2]
    if not runs:
        return list(fronts)
    lines = []
    for p in runs:
        o = np.argsort(p[:, 0])
        lines.append((p[o, 0], p[o, 1], np.sign(np.mean(p[:, 1]))))
    out = []
    for f in fronts:
        if f.get("src") != "gfs" or len(f.get("pts") or []) < 2:
            out.append(f)
            continue
        q = np.asarray(f["pts"], dtype="float64")
        close, side = False, np.zeros(len(q), dtype=bool)
        for bx, by, hemi in lines:
            dx = ((q[:, None, 0] - bx[None, :] + 180.0) % 360.0) - 180.0
            dx = dx * np.cos(np.radians(q[:, None, 1]))
            d = np.min(np.hypot(dx, q[:, None, 1] - by[None, :]), axis=1)
            if float(np.median(d)) < sep:
                close = True
                break
            over = (q[:, 0] >= bx[0]) & (q[:, 0] <= bx[-1]) \
                & (np.sign(q[:, 1]) == hemi)
            if over.any():
                at = np.interp(q[:, 0], bx, by)
                side |= over & (np.abs(q[:, 1]) < np.abs(at) + sep)
        if close or side.mean() > 0.5:
            log.info("surface analysis: the GFS %s front over %s is a "
                     "convergence belt read twice -- dropped", f["kind"],
                     f.get("basin", "?"))
            continue
        out.append(f)
    return out


def detect_fronts(timeout=60, boxes=FRONT_BOXES, mesh=None):
    """Fronts where no desk publishes any, as wire polylines tagged gfs.

    forecast_maps._locate_fronts -- the sector charts' own synthesized
    fronts, rebuilt on 9 Sep 2026 against the coded bulletin (see the note
    above its FRONT_* constants) -- run per basin box on the same GFS
    analysis the ITCZ detector reads. `mesh` takes an already-fetched
    _gfs_fields dict, which is how the tests drive this without the
    network. Returns (runs, valid).

    forecast_maps is imported HERE, not at module scope: it carries cartopy
    and the plotting stack, and a caller that wants the hand analysis alone
    must not pay for it.
    """
    got = mesh if mesh is not None else _gfs_fields(timeout=timeout)
    if got is None:
        return [], None
    try:
        import forecast_maps as FM
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: the front detector needs "
                    "forecast_maps (%s)", e)
        return [], None
    import numpy as np
    # Where the 850 hPa level this whole layer reads is UNDERGROUND, the
    # model's 850 temperature is a lapse-rate extrapolation and its gradient
    # at the rim of an ice sheet or a plateau is a standing thermal step --
    # not an air-mass boundary, but one that clears the gradient gate and the
    # wind-shift gate alike, because the coastal easterlies round Antarctica
    # really are cyclonic. FRONT_ROUGH_MAX was meant to catch this and cannot:
    # it measures SPECKLE, and a three-kilometre plateau is perfectly smooth
    # (globally that gate excludes 0.16% of cells and nothing at all over
    # Antarctica, Greenland or Tibet). So the detector is handed its coverage
    # mask instead, which is what that argument has always been for.
    #
    # The test is physical and needs no invented constant: the surface has to
    # be below the level being analyzed. A mesh built without surface pressure
    # -- the tests' own, and any older cached fetch -- simply passes None and
    # gets the behaviour it had before.
    sfcp = got.get("sfcp")
    aloft = None if sfcp is None else (
        np.asarray(sfcp, dtype="float64") > float(ITCZ_LEVEL_HPA))
    # The scored mode (forecast_maps FRONT_SCORE_COEF): the polar-front jet's
    # axes, once for the whole planet. A mesh without the upper air -- the
    # tests', an older cached fetch -- leaves them None and the detector on
    # its own gates.
    axes = _polar_jet_axes(got)
    upper = {"axes": axes} if axes is not None else None
    owned = []
    for basin, box in boxes:
        # THE SEAM. The boxes tile the globe, and _locate_fronts masks
        # FRONT_EDGE_DEG off whatever extent it is given -- so a front lying
        # across a seam used to be severed, lose 1.4 deg of itself at the cut,
        # and have each half classified and ORIENTED on its own vertices with
        # no knowledge of the other. That is not a hypothetical: on the 14 Sep
        # 2026 06Z analysis one 2224 km cold front across 280E came out as a
        # 1288 km cold front plus a 777 km "stationary" one pointing the
        # opposite way. So each box is widened over its neighbour before the
        # detector sees it, and the runs are handed back to their owners
        # afterwards. The declared FRONT_BOXES are NOT touched -- they are
        # what the non-overlap tests pin, and a widened box must never reach
        # into the coded bulletin's domain, which is why the widening happens
        # only on a side another FRONT_BOX actually abuts.
        wide = _widen(box, boxes)
        cut = _cut(got["lon"], got["lat"], wide,
                   (got["u"], got["v"], got["t"], got["rh"], got["prmsl"])
                   + ((aloft,) if aloft is not None else ()))
        if cut is None:
            continue
        lon2d, lat2d, u, v, t, rh, p = cut[:7]
        cover = cut[7] if len(cut) > 7 else None
        try:
            fronts = FM._locate_fronts(lon2d, lat2d, u, v, t, rh, mslp=p,
                                       cover=cover, extent=list(wide),
                                       upper=upper)
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: front detector failed over %s "
                        "(%s)", basin, e)
            continue
        # The lows that may ANCHOR a front here: forecast_maps' own closed
        # lows, off the same cut, minus the subtropical heat lows (see
        # FRONT_ANCHOR_LAT_MIN). Only asked where forecast_maps asked --
        # a box with no closed low at all never applied the anchor rule.
        try:
            dlat = float(np.median(np.abs(np.diff(lat2d[:, 0])))) or 0.25
            lows = FM._find_mslp_lows(lon2d, lat2d, p, cell_deg=dlat)
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: closed lows unreadable over %s "
                        "(%s)", basin, e)
            lows = []
        cyclones = [(lx, ly) for lx, ly in lows
                    if abs(ly) >= FRONT_ANCHOR_LAT_MIN]
        for kind, xs, ys in fronts:
            wire_kind = FRONT_KIND_WIRE.get(kind)
            if not wire_kind:
                continue
            # One owner per run, decided by where its MIDDLE lies in the
            # box's OWN declared span -- so a front across a seam is drawn
            # once, whole, by the box it mostly belongs to, and its truncated
            # twin in the neighbour is dropped rather than deduped after the
            # fact. A front long on BOTH sides is owned by both boxes; the
            # two copies are trimmed to meet at the seam below
            # (_trim_seam_reach).
            if not _owns(box, wide, xs, ys):
                continue
            # Dropped only when a low DOES anchor it and none of those lows
            # is a cyclone. The ends forecast_maps tested are the raw
            # piece's, a little outside the smoothed ones it hands back, so
            # a front it anchored at the edge of the radius can read as
            # anchored by nothing here -- and that is its call, not a heat
            # low's.
            piece = list(zip(xs, ys))
            if lows and FM._anchored(piece, lows) \
                    and not FM._anchored(piece, cyclones):
                log.info("surface analysis: the GFS %s front over %s is "
                         "anchored only by a subtropical heat low -- "
                         "dropped", wire_kind, basin)
                continue
            owned.append({"kind": wire_kind, "basin": basin,
                          "xs": np.asarray(xs, dtype="float64"),
                          "ys": np.asarray(ys, dtype="float64"),
                          "span": (box[0], box[1])})
    # A run that is its neighbour's twin along most of its length goes
    # FIRST, whole, so the survivor still draws the front across the seam
    # in one piece; only what is left overlapping in PART is trimmed back
    # to its own box.
    for r in owned:
        r["pts"] = np.column_stack([r["xs"], r["ys"]])
    out = []
    for r in _trim_seam_reach(_drop_seam_twins(owned)):
        # Cut at the dateline like the belt is, and thinned the same way.
        # The vertex ORDER is the front's orientation (the pips go on the
        # left of travel), and a run keeps its order.
        for pts in _wrap_runs(r["xs"], r["ys"]):
            out.append({"kind": r["kind"], "pts": pts, "basin": r["basin"],
                        "src": "gfs"})
    out = _drop_seam_twins(out)
    log.info("surface analysis: detector drew %d front run(s) over %d "
             "basins", len(out), len(boxes))
    return out, got["valid"]


# ---------------------------------------------------------------------------
# The tropical cyclone symbols
# ---------------------------------------------------------------------------
# The ATCF class letters that mean "hurricane strength" and "storm strength"
# whatever the wind field on the feed says. Both readings are consulted and
# the STRONGER wins: NHC ships an intensity and NRL sometimes ships only a
# class, and a system is not demoted because the feed that found it is the
# one with less to say about it.
HU_CLS = ("HU", "TY", "STY", "MH")
TS_CLS = ("TS", "STS", "SS")


def symbol_for(vmax_kt, cls=""):
    """'hu' / 'ts' / 'td' -- which glyph a system wears.

    The thresholds are the ones every NHC product uses: 34 kt to tropical
    storm, 64 kt to hurricane.
    """
    try:
        v = float(vmax_kt or 0)
    except (TypeError, ValueError):
        v = 0.0
    c = str(cls or "").upper()
    if v >= 64 or c in HU_CLS:
        return "hu"
    if v >= 34 or c in TS_CLS:
        return "ts"
    return "td"


_SYM_CACHE = None


def symbols(px=SYMBOL_PX):
    """The three TC glyphs as base64 PNG, keyed 'hu' / 'ts' / 'td'.

    The SAME files the drawn tropical outlook charts stamp
    (tropical_outlook_atl's icon_dir set), scaled down here rather than
    redrawn in canvas: the globe and the outlook must not disagree about what
    a hurricane looks like, and an approximation of a logo is a different
    logo. Missing artwork is not an error -- the glyph is simply absent and
    the browser falls back to its own dot.
    """
    global _SYM_CACHE
    if _SYM_CACHE is not None:
        return _SYM_CACHE
    out = {}
    try:
        from PIL import Image
    except ImportError:                                        # noqa: BLE001
        log.warning("surface analysis: Pillow missing, no storm symbols")
        _SYM_CACHE = out
        return out
    for key, name in SYMBOL_FILES.items():
        path = os.path.join(HERE, "icons", name)
        try:
            im = Image.open(path).convert("RGBA")
            w = max(1, int(round(im.width * px / float(im.height))))
            im = im.resize((w, px), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            out[key] = base64.b64encode(buf.getvalue()).decode("ascii")
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: symbol %s unreadable (%s)", name, e)
    _SYM_CACHE = out
    return out


def storms(timeout=25):
    """Every system being advised on right now, as symbol positions.

    fb_storm_globe.live_systems is the app's ONE answer to "what is live" --
    NHC's CurrentStorms for AL/EP/CP, the NRL tcweb catalog for the JTWC
    basins, NHC winning any duplicate, less the invests no outlook names any
    more. Reused rather than re-fetched so the surface analysis cannot show a
    storm the storm globe has dropped (it could: it read active_systems).
    """
    try:
        import fb_storm_globe
        live = fb_storm_globe.live_systems(timeout=timeout) or []
    except Exception as e:                                     # noqa: BLE001
        log.warning("surface analysis: storm list unavailable (%s)", e)
        return []
    out = []
    for s in live:
        lon, lat = s.get("lon"), s.get("lat")
        if lon is None or lat is None:
            continue
        out.append({
            "id": s.get("id", ""), "name": s.get("name", ""),
            "lon": round(float(lon), 2), "lat": round(float(lat), 2),
            "vmax": int(s.get("vmax") or 0),
            "mslp": int(s.get("mslp") or 0),
            "cls": s.get("cls", ""),
            "invest": bool(s.get("invest")),
            "sym": symbol_for(s.get("vmax"), s.get("cls")),
        })
    return out


# ---------------------------------------------------------------------------
# The wire
# ---------------------------------------------------------------------------
def analysis(timeout=25, want_storms=True, want_model=True,
             fresh_s=CACHE_FRESH_S):
    """The whole hand analysis as one wire object, off disk when a recent
    build is already there (see CACHE_FRESH_S) and freshly otherwise.

    `fresh_s=0` forces the fetch -- what the CLI's --now does, and what a
    caller wants when it is checking whether a new issuance has landed.
    `want_model=False` leaves the detected belt out, so a caller can have
    the hand analysis alone without paying for a GRIB.

    The build on disk is reused only by a caller that asked for the same
    families it was built with (`built_with`). There is one cache file for
    every caller, and a `--no-detector` CLI run used to leave a build with
    no GFS fronts or belts in it that the app then served for twenty
    minutes; the other way round, a caller that said no to the detector got
    the app's detector output back.
    """
    built_with = {"storms": bool(want_storms), "model": bool(want_model)}
    got = _cached(fresh_s, built_with)
    if got is not None:
        return got
    got = _build(timeout=timeout, want_storms=want_storms,
                 want_model=want_model)
    got["built_with"] = built_with
    _keep(got)
    return got


def _cached(fresh_s, built_with=None):
    """The last build, if it is younger than `fresh_s` and was built with
    the families `built_with` names. Any failure to read it is simply a
    miss: a corrupt cache costs one fetch, never a traceback on the overlay
    path. A build from before `built_with` was recorded is a miss too, which
    costs one fetch once."""
    if fresh_s <= 0:
        return None
    try:
        if time.time() - os.path.getmtime(CACHE_FILE) > fresh_s:
            return None
        with open(CACHE_FILE, encoding="utf-8") as fh:
            got = json.load(fh)
        if not (isinstance(got, dict) and "fronts" in got):
            return None
        if built_with is not None and got.get("built_with") != built_with:
            return None
        return got
    except (OSError, ValueError):
        return None


def _keep(got):
    """Write the build where the next subprocess will look for it.

    Through a temporary file in the same directory and os.replace, never by
    rewriting CACHE_FILE in place. The meso pane, the storm globe and the
    satellite and space panels each run their own overlay subprocess, and
    two of them can find the cache stale in the same minute. An in-place
    rewrite truncates the file first, so a reader that lands mid-dump got a
    torn JSON, counted it a miss and started a third build -- a third GRIB
    off a NOMADS host that already rate-limits. os.replace is atomic on one
    filesystem: a reader sees the old build or the new one, whole."""
    tmp = f"{CACHE_FILE}.{os.getpid()}.tmp"
    try:
        os.makedirs(os.path.dirname(CACHE_FILE), exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(got, fh)
        os.replace(tmp, CACHE_FILE)
    except (OSError, TypeError, ValueError) as e:               # noqa: BLE001
        log.warning("surface analysis: cache not written (%s)", e)
        try:
            os.remove(tmp)
        except OSError:
            pass


def _build(timeout=25, want_storms=True, want_model=True):
    """The fetch itself.

    Every family is independent and every one degrades on its own: a coded
    bulletin that will not fetch leaves the waves and the ITCZ standing, and
    a TAFB outage leaves the fronts. The keys are always present, so the
    viewer can tell "the desk drew none" from "the fetch died" the way the
    rest of the overlay bundle lets it -- an empty list is an answer.
    """
    out = {"fronts": [], "centers": [], "waves": [], "itcz": [],
           "storms": [], "sym": {}, "valid": "", "valid_fill": "",
           "tafb": "", "guam": "", "model": "", "source": "",
           "colors": {"front": dict(FRONT_COLORS), "stnry_alt": STNRY_ALT,
                      "center": dict(CENTER_COLORS),
                      "wave": WAVE_COLOR, "itcz": ITCZ_COLOR,
                      "itcz_dash": list(ITCZ_DASHES)}}
    src = []
    for wmo in CODSUS_WMO:
        try:
            issues = [(t, i) for t, i in
                      products(wmo, timeout=timeout, back=CODSUS_BACK) if t]
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: %s unavailable (%s)", wmo, e)
            continue
        if not issues:
            continue
        newest = parse_codsus(*issues[0])
        if not newest["fronts"] and not newest["centers"]:
            continue
        older = [parse_codsus(t, i) for t, i in issues[1:]]
        coded, filled_from = fill_beyond(newest, older)
        out["fronts"] = coded["fronts"]
        out["centers"] = coded["centers"]
        out["valid"] = _stamp(newest["valid"])
        out["valid_fill"] = _stamp(filled_from) if filled_from else ""
        src.append(f"WPC/OPC/NHC unified surface analysis ({wmo})"
                   + (f", {out['valid_fill']} beyond the newest issuance's "
                      "reach" if out["valid_fill"] else ""))
        break               # ASUS01 is ASUS02 rounded off, never an addition
    waves, belts, tafb_at, tafb_got = tafb(timeout=timeout)
    out["waves"], out["itcz"] = waves, belts
    out["tafb"] = _stamp(tafb_at)
    if tafb_got:
        src.append("NHC TAFB tropical weather discussion ("
                   + " · ".join(tafb_got) + ")")
    # ...and the third desk, WFO Guam, for the west Pacific monsoon trough
    guam_runs, guam_at = guam(timeout=timeout)
    if guam_runs:
        out["guam"] = _stamp(guam_at)
        src.append(f"WFO Guam tropical weather discussion ({GUAM_WMO})")
    if want_model:
        # LAST, and appended rather than merged: the desks' features stay
        # first in every list so the viewer paints the analysis over the
        # diagnosis anywhere the boxes ever come to touch. ONE fetch feeds
        # both detectors.
        try:
            mesh = _gfs_fields(timeout=timeout)
        except Exception as e:                                 # noqa: BLE001
            log.warning("surface analysis: GFS fields unavailable (%s)", e)
            mesh = None
        belts, fronts = [], []
        if mesh is not None:
            try:
                belts, _at = detect_itcz(mesh=(mesh["lon"], mesh["lat"],
                                               mesh["u"], mesh["v"],
                                               mesh["valid"]))
            except Exception as e:                             # noqa: BLE001
                log.warning("surface analysis: ITCZ detector failed (%s)", e)
            try:
                fronts, _at = detect_fronts(mesh=mesh)
            except Exception as e:                             # noqa: BLE001
                log.warning("surface analysis: front detector failed (%s)",
                            e)
            out["model"] = _stamp(mesh["valid"])
            # ...and the SAME field redraws the desks' own belt between
            # the positions they stated, which is the other half of the
            # same question: the detector answers it where nobody analyzed,
            # the fit answers it between two points somebody did.
            out["itcz"] = fit_belts(out["itcz"], mesh)
        if guam_runs:
            # Guam's few positions drawn on the detected trough, and the
            # detected line then gives the desk its ground
            guam_runs = draw_on_field(guam_runs, belts, mesh)
            belts = yield_to_desk(belts, GUAM_DOMAIN)
        fitted = sorted({z["src"] for z in out["itcz"] + guam_runs
                         if z.get("fit")})
        # ...and where the detector's boxes stop at a desk's edge or at each
        # other, the belt is joined across the seam rather than stepped
        out["itcz"] = join_belt_seams(out["itcz"] + guam_runs + belts)
        # ...and a detected front that is only the belt read twice goes,
        # weighed against every belt on the map, the desks' and the model's
        fronts = _drop_fronts_on_belts(fronts, out["itcz"])
        out["fronts"] = out["fronts"] + fronts
        whose = {("tafb",): "TAFB's", ("guam",): "WFO Guam's"}.get(
            tuple(fitted), "the desks'")
        did = ([]
               + (["detectors (ITCZ, fronts) where no desk analyzes"]
                  if belts or fronts else [])
               + ([f"the analyzed belt drawn between {whose} own positions"]
                  if fitted else []))
        if did:
            src.append(f"GFS 0.25° {ITCZ_LEVEL_HPA} hPa "
                       + " · ".join(did))
    else:
        out["itcz"] = out["itcz"] + guam_runs
    if want_storms:
        out["storms"] = storms(timeout=timeout)
        if out["storms"]:
            out["sym"] = symbols()
    out["source"] = " · ".join(src)
    return out


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="The hand surface analysis (fronts, tropical waves, "
                    "ITCZ / monsoon trough) as JSON geometry.")
    ap.add_argument("out", nargs="?", help="write here instead of stdout")
    ap.add_argument("--no-storms", action="store_true",
                    help="skip the live tropical cyclone symbols")
    ap.add_argument("--no-detector", action="store_true",
                    help="the hand analysis alone: no GFS-detected belt or "
                         "fronts over the basins no desk publishes")
    ap.add_argument("--now", action="store_true",
                    help="fetch rather than reuse the build on disk, "
                         f"however young it is (default: reuse for "
                         f"{CACHE_FRESH_S // 60} min)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(levelname)s %(name)s: %(message)s")
    blob = json.dumps(analysis(want_storms=not a.no_storms,
                               want_model=not a.no_detector,
                               fresh_s=0 if a.now else CACHE_FRESH_S))
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            fh.write(blob)
    else:
        print(blob)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
