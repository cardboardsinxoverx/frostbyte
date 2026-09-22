#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
JTWC's Significant Tropical Weather Advisory, read as DATA.

What it is
----------
JTWC's answer to NHC's Tropical Weather Outlook. Two bulletins, split by
geography rather than hemisphere:

  ABPW10 PGTW  Western North Pacific (180 to the Malay Peninsula) and the
               South Pacific (South America to 135E)
  ABIO10 PGTW  North Indian Ocean (Malay Peninsula to Africa) and the South
               Indian Ocean (135E to Africa)

Each area lists its SUSPECT AREAS -- the disturbances JTWC is watching, most
of them numbered invests -- with a position and a single rated claim: the
potential for a significant tropical cyclone to develop within the next 24
hours, LOW, MEDIUM or HIGH (HIGH meaning a Tropical Cyclone Formation Alert
is out). JTWC's own graphic circles each one in yellow, orange or red. There
is no seven-day odds and no shape: the text gives a point.

Why one parser
--------------
Two products read this bulletin: the West Pacific outlook chart
(tropical_outlook_wpac, and the shear chart that borrows its reader) and the
storm globe (fb_storm_globe). They used to be one regex block inside the
chart, and a second copy for the globe would have been a second opinion
about which invests exist. So the reading lives here, with no plotting
imports, and both ask it.

What the old reader got wrong, kept here so nobody puts it back
---------------------------------------------------------------
Measured on 1,684 real bulletins sampled across 2020-2026, the old reader
run beside this one. 607 suspect areas agree exactly; every disagreement
was one of:

* "UPGRADED TO" read as promotion to a warning. JTWC's routine wording for
  a RATING change is "...WITHIN THE NEXT 24 HOURS IS UPGRADED TO MEDIUM",
  so the chart dropped the ring at exactly the moment it became news and
  got it back at the next 06Z issue ("REMAINS MEDIUM"). 246 areas in that
  sample. Promotion is "IS NOW THE SUBJECT OF A ... WARNING".
* The rating taken off the first "NEXT 24 HOURS" with LOW, MEDIUM or HIGH
  within 80 characters. The boilerplate "REFERENCE THE FLEET WEATHER CENTER
  SAN DIEGO HIGH WINDS AND SEAS PRODUCT" sits right there, and made a LOW
  invest HIGH. The rating is read off JTWC's one fixed sentence instead.
* The position taken off the LAST "NEAR" in the paragraph -- which is
  wherever the prose last mentioned a place, and in one bulletin a
  paragraph pasted from the issue before. The position is the one the
  paragraph introduces as the system's own ("IS NOW LOCATED NEAR",
  "HAS PERSISTED NEAR").
* Substring tests run across line breaks: "NO LONGER\nSUSPECT" is not
  "NO LONGER SUSPECT", so a disturbance JTWC had dropped kept its ring.
  Everything here is matched on the paragraph with its whitespace squashed.

And two traps the new reader has to step around: a reference to a Formation
Alert CANCELLATION goes out under the same WTxx2x heading as an alert, and a
bulletin's own numbering has shipped as "1. :" with no area name at all.

The Formation Alert
-------------------
A HIGH suspect area is one JTWC has put a Tropical Cyclone Formation Alert
on: its own product (WTPN21 PGTW and kin, one per invest, at
products/<basin><nn><yy>web.txt), which DOES give a shape -- "WITHIN 130 NM
EITHER SIDE OF A LINE FROM 15.7N 141.7E TO 16.1N 137.8E", drawn on JTWC's
graphic as a red box whose short sides sit on the two points, or, less
often, "WITHIN A 100 NM RADIUS OF 17.2S 147.9E". parse_tcfa reads it: 320
alerts sampled across 2020-2026 read as 272 boxes, 15 circles and 33
cancellations, with nothing left over.

JTWC reuses invest numbers all season, so the file for 99W can still hold
the alert an EARLIER 99W had, and an alert's DDHHMM stamps carry no month.
An alert is only believed where the bulletin points at it -- see
fb_storm_globe.jtwc_areas.

All of these are US Government products and carry no copyright; the
paragraph text rides verbatim so the map can show what JTWC actually wrote.

    python fb_jtwc_stwa.py [bulletin.txt ...]     # parse files, or the live pair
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

import calendar
import logging
import math
import re
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

URLS = {
    "ABPW10": "https://www.metoc.navy.mil/jtwc/products/abpwweb.txt",
    "ABIO10": "https://www.metoc.navy.mil/jtwc/products/abioweb.txt",
}

# The four areas, by the words the bulletin heads them with. `basin` is the
# ATCF basin a system there is numbered in -- both southern areas are SH --
# and `name` is how the map says it.
REGIONS = (
    ("WESTERN NORTH PACIFIC", "WP", "Western North Pacific"),
    ("SOUTH PACIFIC", "SH", "South Pacific"),
    ("NORTH INDIAN OCEAN", "IO", "North Indian Ocean"),
    ("SOUTH INDIAN OCEAN", "SH", "South Indian Ocean"),
)

RATINGS = ("LOW", "MEDIUM", "HIGH")

_MONTHS = {m.upper(): i for i, m in enumerate(calendar.month_abbr) if m}

# A position as JTWC types it -- and as it mistypes it, since this is typed
# by hand: "66..0E" and "149.W" both turn up in the archive.
_POS = (r"(?<![\d.])(\d{1,2}(?:\.{1,2}\d*)?)\s*([NS])[NS]?\s+"
        r"(\d{1,3}(?:\.{1,2}\d*)?)\s*([EW])[EW]?\b")
_POS_RE = re.compile(_POS)


def _squash(text):
    """One space between every word: the bulletin wraps at 70 columns
    wherever it likes, including between NEAR and its latitude."""
    return re.sub(r"\s+", " ", text or "").strip()


def _latlon(lat, lat_h, lon, lon_h):
    """(lat, lon) or None for a position no ocean has ("135N" is 13.5N
    with its point dropped, and guessing where the point went is not
    reading the bulletin)."""
    try:
        la = float(re.sub(r"\.+", ".", lat).rstrip("."))
        lo = float(re.sub(r"\.+", ".", lon).rstrip("."))
    except ValueError:
        return None
    if la > 90 or lo > 180:
        return None
    return (round(la * (-1.0 if lat_h == "S" else 1.0), 2),
            round(lo * (-1.0 if lon_h == "W" else 1.0), 2))


def _nm(a, b):
    """Great-circle nautical miles between two (lat, lon)."""
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = (math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2)
         * math.sin((lo2 - lo1) / 2) ** 2)
    return 3440.065 * 2 * math.asin(min(1.0, math.sqrt(h)))


# Where each area's systems can be: lat, and lon east of Greenwich (0-360),
# with room for what JTWC really files there -- a West Pacific invest east of
# the date line, a disturbance a few degrees into the other hemisphere. A
# position well outside is JTWC's typing, not the storm: "11.6S 11.6E" for a
# disturbance 290 nm from Diego Garcia, "19.8N 20.4E" in the Bay of Bengal,
# "10.5N 86.5E" for a South Indian Ocean invest.
_AREA_BOX = {
    "WESTERN NORTH PACIFIC": (-5.0, 60.0, 90.0, 200.0),
    "NORTH INDIAN OCEAN": (-5.0, 35.0, 30.0, 110.0),
    "SOUTH INDIAN OCEAN": (-60.0, 5.0, 20.0, 140.0),
    "SOUTH PACIFIC": (-60.0, 5.0, 125.0, 295.0),
}
# An invest's letter says which area numbered it, and a position there is
# as good as one in the area the paragraph is filed under: the archive has
# 95P at 13.2S 138.4E and 91S at 9.0S 78.5E written up under the NORTHERN
# areas, and both are right where they say they are.
_LETTER_AREA = {"W": "WESTERN NORTH PACIFIC", "A": "NORTH INDIAN OCEAN",
                "B": "NORTH INDIAN OCEAN", "S": "SOUTH INDIAN OCEAN",
                "P": "SOUTH PACIFIC"}
# How far a disturbance can be from where the same paragraph says it was
# and still count as agreeing with it. JTWC does relocate an invest by
# several hundred miles, so this never rejects a move -- it only recognizes
# a pair of positions that back each other up.
AGREE_NM = 600.0


def home_areas(area, invest=None):
    """The areas a system's position may be in: the paragraph's, and the
    one its invest letter names."""
    m = re.match(r"^\d{2}([A-Z])$", invest or "")
    other = _LETTER_AREA.get(m.group(1)) if m else None
    return (area,) if other in (None, area) else (area, other)


def in_area(areas, ll):
    """Is (lat, lon) somewhere a system in any of `areas` (REGIONS keys)
    can be? True when none of them has a box."""
    boxes = [_AREA_BOX[a] for a in areas if a in _AREA_BOX]
    if not boxes or ll is None:
        return True
    return any(b[0] <= ll[0] <= b[1] and b[2] <= ll[1] % 360.0 <= b[3]
               for b in boxes)


def hemisphere_slips(ll):
    """The positions `ll` would be with a hemisphere letter mistyped: one
    letter, then both. "14.9S 149.W" for 14.9S 149.8E is the archive's own."""
    if ll is None:
        return []
    la, lo = ll
    return [q for q in ((-la, lo), (la, -lo), (-la, -lo)) if q != ll]


def _sane_position(areas, cur, prev):
    """(position, placed) for a paragraph's current position, with a
    hemisphere JTWC mistyped put right or the previous position used.

    Only a current position OUTSIDE the area is doubted. Inside it, a
    position far from the previous one is as often a real relocation, or a
    typo in the previous position, as a typo in this one -- the text alone
    cannot tell those apart (fb_storm_globe asks the Formation Alert where
    there is one). Outside it, the position stands when the previous one
    agrees with it: the system is filed under another area, not mistyped.
    Otherwise the one reading with a single hemisphere letter changed (then
    both) that lands in the area -- and near the previous position, when
    there is one -- is taken as "corrected"; failing that the previous
    position, when it is in the area; failing that nothing is drawn, which
    beats a ring over Africa."""
    if cur is None:
        return None, None
    if in_area(areas, cur):
        return cur, "current"
    if prev is not None and _nm(cur, prev) <= AGREE_NM:
        return cur, "current"
    slips = hemisphere_slips(cur)
    for group in (slips[:2], slips[2:]):
        fits = [q for q in group if in_area(areas, q)
                and (prev is None or _nm(q, prev) <= AGREE_NM)]
        if len(fits) == 1:
            logger.info("JTWC: %s read as %s (a hemisphere mistyped)",
                        cur, fits[0])
            return fits[0], "corrected"
        if fits:
            break
    where = " / ".join(a.title() for a in areas)
    if prev is not None and in_area(areas, prev):
        logger.info("JTWC: %s is outside the %s; ringed at the previous "
                    "position %s", cur, where, prev)
        return prev, "previous"
    logger.info("JTWC: %s is outside the %s; not drawn", cur, where)
    return None, None


def _region(title, number=None, bulletin=None):
    """The area a numbered paragraph is about. By its TITLE, and by its
    number when the title is blank -- the template has shipped "1. :" and
    "2. :" with the whole bulletin underneath them, and paragraph 1 of an
    ABPW10 is the West Pacific whatever it forgot to call itself."""
    t = _squash(title).upper()
    for key, basin, name in REGIONS:
        if t.startswith(key):
            return key, basin, name
    if not t.strip(" :") and number in ("1", "2"):
        order = {"ABPW10": (0, 1), "ABIO10": (2, 3)}.get(bulletin)
        if order:
            return REGIONS[order[int(number) - 1]]
    return None


def _when(dtg, month, year):
    """DDHHMM in a given month, as an aware UTC datetime (None if invalid)."""
    try:
        return datetime(year, month, int(dtg[:2]), int(dtg[2:4]),
                        int(dtg[4:6]), tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


# The SUBJ line's validity window, in every shape it has gone out in:
# "292130Z-300600ZJUL2019" (month and year once, on the end),
# "311800ZAUG2026-010600ZSEP2026" (the start carries its own),
# "310400ZMAR2022-311800ZAPR2022" (so does the start, and the end's month is
# a typo: there is no 31 April) and "130030-130600ZOCT2021" (the start's Z
# forgotten). Only the first shape used to read, so a month-end bulletin --
# 57 of 1,684 in the archive -- lost its issue time, and with it the card's
# age and the key the storm globe closes a renumbered card by.
_WINDOW_RE = re.compile(
    r"(?<!\d)(\d{6})Z?\s*(?:([A-Z]{3})\s*(\d{4}))?\s*-\s*"
    r"(\d{6})Z\s*([A-Z]{3})\s*(\d{4})")


def _valid_window(subject):
    """(start, end) of the bulletin's validity, off the SUBJ line's window
    (see _WINDOW_RE). A start that writes its own month and year is read in
    them. One that does not is read in the END's, except that a window
    starting on the 31st and ending on the 1st started in the month before.
    An end its own month does not have is read as the one nearest the
    start."""
    m = _WINDOW_RE.search(subject or "")
    if not m:
        return None, None
    mon = _MONTHS.get(m.group(5))
    if not mon:
        return None, None
    year = int(m.group(6))
    end = _when(m.group(4), mon, year)
    if m.group(2):
        smon = _MONTHS.get(m.group(2))
        start = _when(m.group(1), smon, int(m.group(3))) if smon else None
    else:
        smon, syear = mon, year
        if int(m.group(1)[:2]) > int(m.group(4)[:2]):
            smon, syear = (12, year - 1) if mon == 1 else (mon - 1, year)
        start = _when(m.group(1), smon, syear)
    if end is None and start is not None:
        end = _dtg_near(m.group(4), start)
    return start, end


def _refs(head):
    """{letter: description} off the amplification line: 'REF A IS A
    TROPICAL CYCLONE FORMATION ALERT. REF B IS A TROPICAL CYCLONE WARNING.'
    Usually AMPN/, and sometimes NARR/ -- both have gone out."""
    out = {}
    m = re.search(r"(?:AMPN|NARR)/(.*?)//", head, re.S)
    if not m:
        return out
    for r in re.finditer(r"REF\s+([A-Z])\s+IS\s+(?:AN?\s+)?(.+?)(?:\.|$)",
                         _squash(m.group(1))):
        out[r.group(1)] = r.group(2).strip()
    return out


def _is_alert(desc):
    d = (desc or "").upper()
    return "FORMATION ALERT" in d and "CANCEL" not in d


# The one sentence JTWC rates a disturbance in. "IS", "REMAINS", "IS
# UPGRADED TO", "IS DOWNGRADED TO" -- read the verb as well as the rating,
# because "upgraded" is news and "remains" is not.
_RATING_RE = re.compile(
    r"(?:WITHIN|IN|DURING|OVER) THE NEXT 24(?: HOURS?| HRS?)? (?:IS |HAS BEEN )?"
    r"(?:(REMAINS) |(UPGRADED|DOWNGRADED|INCREASED|DECREASED|RAISED|LOWERED) "
    r"TO )?(LOW|MEDIUM|HIGH)\b")
_TREND = {"UPGRADED": "upgraded", "INCREASED": "upgraded",
          "RAISED": "upgraded", "DOWNGRADED": "downgraded",
          "DECREASED": "downgraded", "LOWERED": "downgraded"}

# Promotion: the disturbance has become a warned system. The chart and the
# globe both draw that system from the warning feeds, so the suspect-area
# item is history.
_WARNED_RE = re.compile(
    r"SUBJECT OF (?:A |AN )?(?:[A-Z-]+ ){0,3}WARNING"
    r"|UPGRADED TO (?:A |AN )?(?:TROPICAL|SUBTROPICAL|WARNING)"
    r"|HAS (?:DEVELOPED INTO|BECOME) (?:A |AN )?(?:TROPICAL|SUBTROPICAL)"
    r" (?:CYCLONE|DEPRESSION|STORM)")
# A warned system summarized in the disturbance or subtropical part in the
# TROPICAL CYCLONE SUMMARY's own words: "AT 12JUL25 1800Z, SUBTROPICAL
# DEPRESSION 07W (SEVEN) WAS LOCATED NEAR ..." -- a warning, not a suspect.
_SUMMARY_RE = re.compile(r"^AT \d{2}[A-Z]{3}\d{2} \d{4}Z\b")
# "SEE PARA. 1.A.(1)" / "REFER TO 1.C.(1)": the item has moved to another
# part of the bulletin, which carries it from here on.
_XREF_RE = re.compile(r"(?:SEE|REFER TO) (?:PARA(?:GRAPH)?\.? ?)?"
                      r"(\d)\.([ABC])\.(?:\((\d+)\))?")
_DROPPED_RE = re.compile(r"NO LONGER (?:CONSIDERED |DEEMED )?(?:A )?SUSPECT")
_PREV_LEAD = re.compile(r"PREVIOUS(?:LY)? LOCATED(?: ?NEAR)?,? ?$")
_CUR_LEAD = re.compile(
    r"(?:NOW LOCATED|PERSISTED|DEVELOPED|FORMED|LOCATED|RELOCATED(?: TO)?|"
    r"REGENERATED|CONSOLIDATED)(?: ?NEAR)? ?$")


def _item(text, part, n, sec, head_refs, bulletin):
    """One numbered paragraph -> dict, or None for the 'NO OTHER' line."""
    flat = _squash(text).upper()
    if not flat or flat.startswith("NO OTHER") or flat.startswith("NONE"):
        return None
    inv = re.search(r"\bINVEST\s+(\d{2})\s*([A-Z])\b", flat)
    # Every position in the paragraph, split by what the words before it
    # say it is. The description can name other places ("A TUTT CELL NEAR
    # 25N 150E" is not the invest), so the CURRENT position is the first
    # one the paragraph introduces as the system's own.
    prev = cur = None
    near = []
    for m in _POS_RE.finditer(flat):
        ll = _latlon(*m.groups())
        if ll is None:
            continue
        lead = flat[max(0, m.start() - 40):m.start()]
        if _PREV_LEAD.search(lead):
            if prev is None:
                prev = ll
        elif _CUR_LEAD.search(lead):
            if cur is None:
                cur = ll
        elif re.search(r"NEAR ?$", lead):
            near.append(ll)
    if cur is None:
        # A paragraph whose only positions are unlabeled: take the last
        # "NEAR" that is not the previous position, which is what the
        # chart's reader always did.
        near = [q for q in near if q != prev]
        if near:
            cur = near[-1]

    rating = trend = None
    r = _RATING_RE.search(flat)
    if r:
        rating = r.group(3)
        trend = ("remains" if r.group(1) else
                 _TREND.get(r.group(2), "is"))

    alert = None
    elsewhere = False
    for m in re.finditer(r"SEE REF ([A-Z])\s*\(([^)]*)\)", flat):
        desc = head_refs.get(m.group(1), "")
        wmo = _squash(m.group(2))
        if re.match(r"AB(?:PW|IO)\d{2}\b", wmo):
            # handed across the 135E line to the other bulletin, which
            # carries it from now on
            elsewhere = True
            continue
        # The amplification line is authoritative when it is there. A
        # bulletin that names the product without describing it falls back
        # on the WMO heading -- WTxx2x is the formation-alert family -- but
        # a cancellation goes out under the same heading, so without the
        # bulletin's word for it the paragraph's own rating has to agree.
        if desc:
            is_alert = _is_alert(desc)
        else:
            is_alert = (bool(re.match(r"WT[A-Z]{2}2\d\b", wmo))
                        and rating in (None, "HIGH"))
        if is_alert:
            alert = {"ref": m.group(1), "wmo": wmo}
            break

    xref = _XREF_RE.search(flat)
    moved_to = None
    if xref and (xref.group(1) != sec[3] or xref.group(2) != part):
        moved_to = "%s.%s.(%s)" % (xref.group(1), xref.group(2),
                                   xref.group(3) or "1")
    typed = cur
    home = home_areas(sec[0], (inv.group(1) + inv.group(2)) if inv else None)
    cur, placed = _sane_position(home, cur, prev)
    if _SUMMARY_RE.search(flat) or _WARNED_RE.search(flat):
        status = "warning"
    elif moved_to and xref.group(2) == "A":
        status = "warning"
    elif moved_to or elsewhere:
        status = "moved"
    elif _DROPPED_RE.search(flat):
        status = "dropped"
    elif cur is None and prev is not None and "DISSIPATED" in flat:
        status = "dissipated"
    elif cur is not None:
        status = "active"
    elif prev is not None and in_area(home, prev):
        # Still watched, and the current position is the one that did not
        # come through ("NEAR N E, APPROXIMATELY NM NORTH OF ." is a real
        # issue). Where JTWC last put it beats no ring at all -- and says
        # so, see `placed`.
        status, cur, placed = "active", prev, "previous"
    else:
        status = "unknown"

    if alert and status == "active":
        rating = "HIGH"

    key, basin, name = sec[:3]
    return {
        "bulletin": bulletin,
        "para": "%s.%s.(%d)" % (sec[3], part, n),
        "region": name, "basin": basin, "area": key,
        "kind": "subtropical" if part == "C" else "tropical",
        "invest": (inv.group(1) + inv.group(2)) if inv else None,
        "lat": cur[0] if cur else None, "lon": cur[1] if cur else None,
        "prev": list(prev) if prev else None, "placed": placed,
        # the current position as the paragraph typed it, where the ring is
        # somewhere else because of it (see _sane_position)
        "typed": (list(typed) if typed and placed in ("corrected", "previous")
                  else None),
        "moved_to": moved_to,
        "potential": rating, "trend": trend, "tcfa": alert,
        "status": status,
        "text": _verbatim(text),
    }


def _verbatim(text):
    """The paragraph as JTWC wrote it: its own words and its own line
    breaks, minus the indentation the list layout put on the first line."""
    lines = [ln.rstrip() for ln in (text or "").replace("\r", "").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(ln.strip() for ln in lines)


def parse(text):
    """A bulletin -> dict, or None when `text` is not one.

        {"bulletin": "ABPW10", "header": "ABPW10 PGTW 292130", "dtg": ...,
         "issued": aware datetime | None, "valid": (start, end),
         "reissued": bool, "corrected": bool, "subject": str,
         "refs": {"A": "TROPICAL CYCLONE FORMATION ALERT"},
         "items": [ ... every suspect-area paragraph, live or not ... ],
         "text": the whole bulletin}

    Items from the TROPICAL CYCLONE SUMMARY (part A) are not suspect areas
    and are not returned: those are warned systems, and the warning feeds
    carry them with far more than a position.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    nm_end = re.search(r"(?m)^NNNN\s*$", raw)
    if nm_end:
        raw = raw[:nm_end.start()]
    # Offsets found in the upper-cased copy cut the ORIGINAL, so the copy
    # must not move anything: str.upper() turns a stray "ß" into "SS".
    up = "".join(c.upper() if len(c.upper()) == 1 else c for c in raw)
    # The heading as typed, typos included: "PGTW/201900", "2921000", and a
    # "030600MSGID/..." with the line break lost have all gone out.
    hm = re.search(r"^[ \t]*(AB(?:PW|IO)\d{2})[ \t/]+(PGTW)[ \t/]+(\d{6})\d?"
                   r"(?:[ \t]+([A-Z]{3})[ \t]*$)?", up, re.M)
    if not hm or "SIGNIFICANT TROPICAL WEATHER ADVISORY" not in _squash(up):
        return None
    rm = re.search(r"^\s*RMKS/", up, re.M)
    head = up[:rm.start()] if rm else up
    body_at = rm.end() if rm else 0
    sm = re.search(r"SUBJ/(.*?)//", head, re.S)
    subject = _squash(sm.group(1)) if sm else ""
    start, end = _valid_window(subject)
    dtg = hm.group(3)
    issued = None
    if end is None and start is not None:
        issued = _dtg_near(dtg, start)
    elif end is not None:
        issued = _when(dtg, end.month, end.year)
        if issued is None or issued > end + timedelta(hours=1):
            # stamped in the month before the window's end (a 31st that the
            # end's own month does not have lands here too)
            mon, yr = ((12, end.year - 1) if end.month == 1
                       else (end.month - 1, end.year))
            issued = _when(dtg, mon, yr)
    refs = _refs(head)

    out = {
        "bulletin": hm.group(1), "header": " ".join(
            g for g in hm.group(1, 2, 3, 4) if g),
        "dtg": dtg, "issued": issued, "valid": (start, end),
        "reissued": "REISSUED" in subject, "corrected": (
            "CORRECTED" in subject or hm.group(4) == "COR"),
        "subject": _squash(re.sub(
            r"\b(?:REISSUED|CORRECTED)\b|/", " ",
            _WINDOW_RE.sub("", subject).rstrip(" /"))),
        "refs": refs, "items": [], "text": raw.strip(),
    }

    # The numbered top-level paragraphs: "1. WESTERN NORTH PACIFIC AREA
    # (180 TO MALAY PENINSULA):", "3. JUSTIFICATION FOR REISSUE: ...".
    # A paragraph number is a digit, a point and a WORD -- "1.A.(1) FOR
    # FURTHER DETAILS." wrapped onto the start of a line is a
    # cross-reference, and reading it as paragraph 1 swallowed every item
    # after it. Or a bare colon: the template has shipped "1. :".
    tops = list(re.finditer(
        r"(?m)^[ \t]*(\d)\.(?:[ \t]+(?=[A-Z]{2})|[ \t]*(?=:))", up[body_at:]))
    for i, t in enumerate(tops):
        a = body_at + t.end()
        b = body_at + tops[i + 1].start() if i + 1 < len(tops) else len(up)
        block = up[a:b]
        title = block.split("(", 1)[0].split(":", 1)[0]
        reg = _region(title, t.group(1), out["bulletin"])
        if reg is None:
            continue                  # a JUSTIFICATION, not an area
        sec = reg + (t.group(1),)
        parts = list(re.finditer(
            r"(?m)^[ \t]*([A-C])\.[ \t]*(TROPICAL CYCLONE SUMMARY|"
            r"TROPICAL DISTURBANCE SUMMARY|SUBTROPICAL SYSTEM SUMMARY)\s*:",
            block))
        for j, p in enumerate(parts):
            if p.group(1) == "A":
                continue
            pa = p.end()
            pb = parts[j + 1].start() if j + 1 < len(parts) else len(block)
            # Offsets into `block` index the ORIGINAL text too (the
            # upper-cased copy moves nothing), so the paragraph can be cut
            # from the bulletin as JTWC typed it.
            chunk = raw[a + pa:a + pb]
            # Item markers are INDENTED. Every one in six years of the
            # archive is; the "(1)" that turns up at column 0 is a wrapped
            # "PARA 1.B.(1)" from the line before.
            nums = list(re.finditer(r"(?m)^[ \t]+\((\d+)\)[ \t]*", chunk))
            spans = [(int(nm.group(1)), nm.end(),
                      nums[k + 1].start() if k + 1 < len(nums) else len(chunk))
                     for k, nm in enumerate(nums)]
            # A lone disturbance is sometimes written straight after the
            # part's colon with no "(1)" in front of it, and the "(2) NO
            # OTHER SUSPECT AREAS." line under it is the only numbering.
            lead_end = nums[0].start() if nums else len(chunk)
            if chunk[:lead_end].strip() and (not nums or spans[0][0] > 1):
                spans.insert(0, (1, 0, lead_end))
            for n, ia, ib in spans:
                para = re.sub(r"\s*//\s*$", "", chunk[ia:ib].rstrip())
                got = _item(para, p.group(1), n, sec, refs, out["bulletin"])
                if got is not None:
                    out["items"].append(got)
    _follow_moves(out["items"])
    return out


def _follow_moves(items):
    """An invest that changes parts mid-life is written in two halves: the
    old paragraph keeps the position ("...IS NOW LOCATED NEAR 30.5N 123.6E.
    SEE PARA. 1.C.(1) FOR CURRENT INFORMATION") and the new one opens
    straight into the satellite description with the rating at the end and
    no position at all. Neither half alone is a ring, so the position
    follows the pointer."""
    by_para = {it["para"]: it for it in items}
    for it in items:
        dest = by_para.get(it.get("moved_to") or "")
        if (dest is None or it["lat"] is None or dest["lat"] is not None
                or dest["status"] not in ("unknown", "active")):
            continue
        dest["lat"], dest["lon"] = it["lat"], it["lon"]
        dest["prev"] = dest["prev"] or it["prev"]
        dest["invest"] = dest["invest"] or it["invest"]
        dest["placed"] = "from " + it["para"]
        dest["status"] = "active"


def suspect_areas(bulletin):
    """The disturbances a bulletin is still watching: live, and placed."""
    if not bulletin:
        return []
    return [it for it in bulletin.get("items", [])
            if it["status"] == "active" and it["lat"] is not None]


def fetch(which="ABPW10", timeout=20):
    """The bulletin's text off JTWC's server, or "" on any failure."""
    return fetch_url(URLS[which], "SIGNIFICANT TROPICAL", timeout=timeout)


# When the server says each product fetch_url last brought back was posted
# (its Last-Modified), by URL. JTWC reuses invest numbers all season and an
# alert's own stamps carry no month, so a file left over from an earlier
# invest can otherwise only be dated by its DDHHMM landing near the
# bulletin's -- a thin margin. The server's date is not thin.
_MODIFIED = {}


def last_modified(url):
    """The aware UTC Last-Modified of what fetch_url last returned for
    `url`, or None (never fetched, the fetch failed, or no header)."""
    return _MODIFIED.get(url)


def fetch_url(url, marker, timeout=20):
    """A JTWC text product, or "" on any failure -- including a 200 that is
    not the product (`marker` is a phrase every real one carries). The
    product's Last-Modified is kept for last_modified.

    verify=False for the reason every JTWC fetch in the suite uses it: the
    metoc.navy.mil chain does not validate against the certifi bundle."""
    import requests
    from email.utils import parsedate_to_datetime
    _MODIFIED.pop(url, None)
    try:
        r = requests.get(url, headers={"User-Agent": "FrostByte/1.0"},
                         verify=False, timeout=timeout)
        if r.status_code == 200 and marker in r.text.upper():
            try:
                when = parsedate_to_datetime(r.headers.get("Last-Modified"))
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                _MODIFIED[url] = when.astimezone(timezone.utc)
            except (TypeError, ValueError, IndexError):
                pass
            return r.text
    except Exception as e:                                     # noqa: BLE001
        logger.info("JTWC: %s unavailable (%s)", url.rsplit("/", 1)[-1], e)
    return ""


# ---------------------------------------------------------------------------
# THE FORMATION ALERT
# ---------------------------------------------------------------------------
_PRODUCTS = "https://www.metoc.navy.mil/jtwc/products/"
# An invest's letter says which of JTWC's product families it files under.
_ALERT_FAMILY = {"W": "wp", "A": "io", "B": "io", "S": "sh", "P": "sh"}


def tcfa_url(invest, when):
    """Where JTWC posts the Formation Alert for `invest` ("99W"), or None.

    "wp9926web.txt" for INVEST 99W in 2026. The Southern Hemisphere files
    by SEASON, which JTWC starts on 1 July -- INVEST 93S in October 2021 is
    sh9322 -- and the archive's own names are how that was checked."""
    m = re.match(r"^(\d{2})([A-Z])$", (invest or "").strip().upper())
    if not m or m.group(2) not in _ALERT_FAMILY or when is None:
        return None
    fam = _ALERT_FAMILY[m.group(2)]
    year = when.year + (1 if fam == "sh" and when.month >= 7 else 0)
    return "%s%s%s%02dweb.txt" % (_PRODUCTS, fam, m.group(1), year % 100)


def _dtg_near(dtg, ref):
    """DDHHMM as the datetime nearest `ref`, looking a month either side --
    the alert writes no month or year anywhere in its text."""
    if not dtg or ref is None:
        return None
    best = None
    for dm in (-1, 0, 1):
        y, m = ref.year, ref.month + dm
        if m < 1:
            y, m = y - 1, 12
        elif m > 12:
            y, m = y + 1, 1
        t = _when(dtg, m, y)
        if t is not None and (best is None or abs(t - ref) < abs(best - ref)):
            best = t
    return best


def parse_tcfa(text, ref=None):
    """A Tropical Cyclone Formation Alert -> dict, or None when not one.

        {"header": "WTPN21 PGTW 271100", "dtg", "issued", "expires",
         "invest": "99W" | None, "invests": every invest the text names,
         "cancelled", "reissued", "corrected",
         "shape": "line" | "radius" | None,
         "width_nm": the half-width either side of the line, or the radius,
         "line": ((lat, lon), (lat, lon)) | None, "point": (lat, lon) | None,
         "center": the circulation center JTWC placed, (lat, lon) | None,
         "motion", "winds", "window", "summary", "remarks", "expiry",
         "text"}

    `ref` dates the DDHHMM stamps, which carry no month or year: the
    header is taken as the one nearest `ref` (default: now) and the expiry
    as the one nearest a day after that. "summary", "remarks" and "expiry"
    are paragraphs 1, 2 and 3 verbatim.
    """
    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    end = re.search(r"(?m)^NNNN\s*$", raw)
    if end:
        raw = raw[:end.start()]
    up = "".join(c.upper() if len(c.upper()) == 1 else c for c in raw)
    sm = re.search(r"SUBJ/(.*?)//", up, re.S)
    subject = _squash(sm.group(1)) if sm else ""
    if "FORMATION ALERT" not in subject:
        return None
    hm = re.search(r"^[ \t]*(WT[A-Z]{2}\d{2})[ \t/]+([A-Z]{4})[ \t/]+(\d{6})\d?"
                   r"(?:[ \t]+([A-Z]{3})[ \t]*$)?", up, re.M)
    rm = re.search(r"^\s*RMKS/", up, re.M)
    body_at = rm.end() if rm else (sm.end() if sm else 0)
    paras = {}
    tops = list(re.finditer(
        r"(?m)^[ \t]*(\d)\.(?:[ \t]+(?=[A-Z]{2})|[ \t]*(?=[A-Z]{2,}))",
        up[body_at:]))
    for i, t in enumerate(tops):
        a = body_at + t.end()
        b = body_at + tops[i + 1].start() if i + 1 < len(tops) else len(up)
        paras.setdefault(t.group(1), _verbatim(re.sub(r"\s*//\s*$", "",
                                                      raw[a:b].rstrip())))
    # "...TO 9.2N 125.6EWITHIN THE NEXT 12 TO 24 HOURS" has gone out, and
    # without the space the line's second point is not a position.
    one = re.sub(r"(\d[NSEW])(?=WITHIN\b)", r"\1 ",
                 _squash(paras.get("1", "")).upper())
    whole = _squash(up)

    inv = (re.search(r"\bINVEST\s+(\d{2})\s*([A-Z])\b", subject)
           or re.search(r"\bINVEST\s+(\d{2})\s*([A-Z])\b", whole))
    # Every invest the alert names. The SUBJ line is typed by hand too:
    # "(INVEST 93W)" over remarks about 93S, "(INVEST 95W)" over 96W's.
    invests = []
    for m in re.finditer(r"\bINVEST\s+(\d{2})\s*([A-Z])\b",
                         subject + " " + whole):
        if m.group(1) + m.group(2) not in invests:
            invests.append(m.group(1) + m.group(2))
    cancelled = "CANCEL" in subject or bool(re.search(r"THIS CANCELS REF", whole))

    shape = width = line = point = None
    # "WITHIN 130 NM EITHER SIDE", and as typed: "065 NM ON EITHER SIDE",
    # "100 NM OF EITHER SIDE"
    m = re.search(r"WITHIN (\d+) ?NM (?:ON |OF )?EITHER SIDE OF A LINE FROM " +
                  _POS + r" TO " + _POS, one)
    if m:
        a = _latlon(*m.group(2, 3, 4, 5))
        b = _latlon(*m.group(6, 7, 8, 9))
        if a and b:
            shape, width, line = "line", int(m.group(1)), (a, b)
    else:
        m = re.search(r"WITHIN (?:A )?(\d+) ?NM RADIUS OF " + _POS, one)
        if m:
            p = _latlon(*m.group(2, 3, 4, 5))
            if p:
                shape, width, point = "radius", int(m.group(1)), p
    cm = re.search(r"CIRCULATION CENTER IS LOCATED ?NEAR " + _POS, one)
    center = _latlon(*cm.group(1, 2, 3, 4)) if cm else None
    mm = re.search(r"THE SYSTEM IS ((?:MOVING [A-Z-]+ AT \d+ KNOTS?)|"
                   r"(?:QUASI-STATIONARY(?: AT \d+ KNOTS?)?)|STATIONARY)", one)
    wm = re.search(r"WINDS IN THE AREA ARE ESTIMATED TO BE (\d+ TO \d+ KNOTS)",
                   one)
    nm_ = re.search(r"WITHIN THE NEXT (\d+ TO \d+ HOURS)", one)
    xm = re.search(r"CANCELL?ED BY (\d{6})Z", whole)

    dtg = hm.group(3) if hm else ""
    issued = _dtg_near(dtg, ref or datetime.now(timezone.utc))
    expires = (_dtg_near(xm.group(1), issued + timedelta(hours=24))
               if xm and issued else None)
    return {
        "header": " ".join(g for g in hm.group(1, 2, 3, 4) if g) if hm else "",
        "dtg": dtg, "issued": issued, "expires": expires,
        "invest": (inv.group(1) + inv.group(2)) if inv else None,
        "invests": invests,
        "cancelled": cancelled, "reissued": "REISSUED" in subject,
        "corrected": ("CORRECTED" in subject
                      or bool(hm and hm.group(4) == "COR")),
        "shape": None if cancelled else shape,
        "width_nm": width, "line": line, "point": point, "center": center,
        "motion": mm.group(1) if mm else None,
        "winds": wm.group(1) if wm else None,
        "window": nm_.group(1) if nm_ else None,
        "summary": paras.get("1", ""), "remarks": paras.get("2", ""),
        "expiry": paras.get("3", ""), "text": raw.strip(),
    }


if __name__ == "__main__":
    import sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    texts = ([open(p, errors="replace").read() for p in sys.argv[1:]]
             or [fetch(k) for k in URLS])
    for t in texts:
        b = parse(t)
        if b is None:
            print("(not a bulletin)")
            continue
        print(b["header"], "issued", b["issued"], "refs", b["refs"])
        for it in b["items"]:
            print("  %-8s %-7s %-10s %-6s %-9s %s %s" % (
                it["para"], it["invest"] or "-", it["status"],
                it["potential"] or "-", it["trend"] or "-",
                (it["lat"], it["lon"]), "TCFA" if it["tcfa"] else ""))
