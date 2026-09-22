#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Storm reports and damage surveys — what actually happened, as data.

WHY THIS EXISTS
    Every other severe product in this suite is a FORECAST or an ANALYSIS: the
    outlook says what may happen, the mesoanalysis says what the atmosphere is
    doing. Neither of them says what it DID. That answer is a different kind of
    datum — a point, a time, a magnitude and a sentence somebody typed — and
    until now the only piece of it in the tree was the lat/lon pair
    severe_verify.py keeps to score the 14-day outlook against.

    This is the whole record, read once and normalized, for the damage-reports
    globe (fb_damage_globe) and the charts that plot it (damage_reports.py).

THREE FEEDS, AND THEY ARE NOT THE SAME THING
    Which one answers depends on what is being asked, so all three are here and
    the reader picks:

      lsr   IEM's archive of NWS Local Storm Reports. Every report type, every
            WFO (Alaska, Hawaii, Puerto Rico and Guam included), any UTC
            window, on the map within minutes of the office sending it. This is
            what is LIVE, and it is preliminary by construction: a spotter's
            call, a gauge reading, a trained observer's estimate.

      spc   SPC's filtered daily CSV. Tornado, hail and wind only, on the 12Z
            convective day, CONUS. Fewer reports than the LSR feed for the same
            day, and deliberately so: it is de-duplicated and quality-controlled,
            and it is the set SPC verifies its own outlooks against — so it is
            the set to use when a number has to line up with SPC's number.

      dat   The NWS Damage Assessment Toolkit. Not reports at all: SURVEYS.
            A meteorologist stood at that point days later and rated what the
            wind did to a specific structure — damage indicator, degree of
            damage, the wind speed that implies — and the tornado tracks carry
            the EF rating, path length and width, injuries and deaths that go
            in the record. It lags the event by days and it is the only feed
            that is about DAMAGE rather than about weather.

    A report from any of them comes back as the same dict (see `norm`), so
    nothing downstream has to know which feed it is looking at.

THE UNITED STATES, AND ONLY THE UNITED STATES
    All three are NWS products. No other country publishes a free, real-time,
    point-level report feed: Europe's analogue is ESSL's European Severe
    Weather Database, which is licensed rather than open; Canada's Northern
    Tornadoes Project publishes damage surveys but nothing live; Australia's
    BOM archive is retrospective. So the charts frame on US boxes and the globe
    opens over CONUS, and that is a property of the data rather than a decision
    anybody made here.

CACHING
    A convective day that is a week old will never change again; one from this
    morning changes every few minutes, and a damage survey keeps changing for
    weeks while offices finish their work. So the cache expires by the AGE OF
    THE EVENT, not by the age of the file — see `_ttl`. Same rule the b-decks
    and severe_verify's truth bank use, for the same reason.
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
import io
import csv
import json
import time
import logging
from datetime import datetime, timedelta, timezone

import requests

log = logging.getLogger("fb_lsr")

try:
    import fb_paths
    CACHE_DIR = os.path.join(fb_paths.CACHE_DIR, "lsr")
except Exception:                                          # noqa: BLE001
    CACHE_DIR = os.path.join("cache", "lsr")

HEADERS = {"User-Agent": "FrostByte-storm-reports/1.0 (weather analysis)"}

IEM_LSR = "https://mesonet.agron.iastate.edu/geojson/lsr.geojson"
SPC_REPORTS = "https://www.spc.noaa.gov/climo/reports/{ymd}_rpts_filtered.csv"
# The DamageViewer FeatureServer, which is the DAT's public face. Layer 0 is
# the survey POINTS (one per rated structure), 1 the tornado TRACKS, 2 the
# damage polygons. The apps.dat.noaa.gov host the browser viewer talks to
# refuses anonymous requests; this one does not.
DAT_BASE = ("https://services.dat.noaa.gov/arcgis/rest/services/"
            "nws_damageassessmenttoolkit/DamageViewer/FeatureServer")
DAT_POINTS, DAT_TRACKS = 0, 1
# ArcGIS pages at the service's own maxRecordCount and says so; ask for its
# ceiling rather than a number of our own that could quietly truncate an
# outbreak.
DAT_PAGE = 2000

# CANADA. The Northern Tornadoes Project (Western University) publishes its
# verified damage surveys as open ArcGIS layers -- rated tornado points, the
# damage centrelines, and the downbursts it surveys alongside them. It is the
# closest thing outside the United States to the DAT: surveys rather than
# live reports, and nothing to poll between events.
#
# The date column is spelled differently per layer ("Date_" on the tornado
# layers, "Date" on the downburst one), which is why it is carried in the
# table rather than assumed.
NTP_BASE = ("https://services.arcgis.com/rGKxabTU9mcXMw7k/arcgis/rest/"
            "services/Damage_Locations_(Open_Data)/FeatureServer")
NTP_LAYERS = {
    "torn": dict(layer=2, date="Date_", kind="torn"),
    "wind": dict(layer=1, date="Date", kind="wind"),
}
NTP_TRACKS = dict(layer=3, date="Date_")

SOURCES = ("lsr", "spc", "dat", "ntp")

# What each feed is called on a chart's provenance line and in the pickers.
# One table, so the launcher, the plates and the globe cannot describe the
# same fetch three different ways.
SOURCE_LABEL = {
    "lsr": "NWS Local Storm Reports (IEM archive)",
    "spc": "SPC filtered storm reports",
    "dat": "NWS Damage Assessment Toolkit survey points",
    "ntp": "Northern Tornadoes Project (Western University)",
}

# Which feeds are SURVEYS rather than reports — days behind the event, and
# the only ones that carry a rating. Asked for by anything that has to decide
# whether "the last six hours" is a sensible thing to request.
SURVEY_SOURCES = ("dat", "ntp")


# ===========================================================================
# THE HAZARD FAMILIES
#
# The NWS publishes something like sixty LSR type strings, which is the right
# granularity for a text product and far too many for a switch rack or a
# legend. They collapse to eight families here — enough that a winter event
# and a flood event each read as themselves, few enough that the map has a key
# somebody can hold in their head.
#
# Keyed on the TYPETEXT, not on the one-letter code. The codes are reused
# across eras and at least one of them ('M') answers to two different texts in
# the same day's feed; the strings are what the offices actually type and they
# are stable. `code` below is kept for provenance only.
# ===========================================================================
HAZARDS = {
    "torn":   dict(label="Tornado", color="#FF2D2D", rank=0,
                   tip="Tornadoes, landspouts, waterspouts and funnel clouds"),
    "wind":   dict(label="T'storm wind", color="#3FA7FF", rank=1,
                   tip="Thunderstorm wind damage and measured gusts, "
                       "over land and over water"),
    "hail":   dict(label="Hail", color="#39D353", rank=2,
                   tip="Hail, by largest stone reported"),
    "flood":  dict(label="Flooding", color="#2ECC9B", rank=3,
                   tip="Flash flooding, river and areal flooding, coastal "
                       "flooding, storm surge and debris flows"),
    "rain":   dict(label="Heavy rain", color="#7FE3C5", rank=4,
                   tip="Rainfall totals, from gauges and trained observers"),
    "winter": dict(label="Snow & ice", color="#9BB8FF", rank=5,
                   tip="Snow, sleet, freezing rain, ice, blizzard conditions "
                       "and avalanches"),
    "nonconv": dict(label="Non-t'storm wind", color="#C9A227", rank=6,
                    tip="High wind and gusts with no thunderstorm behind "
                        "them, and dust storms"),
    "other":  dict(label="Other", color="#B088F9", rank=7,
                   tip="Lightning, fog, heat, cold, wildfire, surf, rip "
                       "currents and everything else an office reports"),
}

# The three SPC calls a storm report, in the order every SPC product draws
# them. A chart asking for "severe" means these and nothing else.
SEVERE = ("torn", "wind", "hail")

# typetext keyword -> family. Tested in order and the FIRST hit wins, which is
# what makes the qualifiers work: "MARINE TSTM WIND" has to reach the
# thunderstorm-wind rule before the bare "WIND" rule, and "NON-TSTM WND GST"
# has to reach the non-convective rule before either.
_FAMILY_RULES = (
    ("TORNADO", "torn"), ("LANDSPOUT", "torn"), ("WATERSPOUT", "torn"),
    ("FUNNEL", "torn"),
    ("NON-TSTM", "nonconv"), ("NON TSTM", "nonconv"), ("HIGH SUST", "nonconv"),
    ("HIGH WIND", "nonconv"), ("DUST STORM", "nonconv"), ("DUST DEVIL", "nonconv"),
    ("TSTM WND", "wind"), ("TSTM WIND", "wind"), ("THUNDERSTORM WIND", "wind"),
    ("HAIL", "hail"),
    ("FLASH FLOOD", "flood"), ("FLOOD", "flood"), ("STORM SURGE", "flood"),
    ("DEBRIS FLOW", "flood"), ("MUDSLIDE", "flood"), ("HIGH ASTR", "flood"),
    # THE WINTER RULES COME BEFORE THE RAIN RULE. "FREEZING RAIN" is a
    # winter hazard that happens to have the word RAIN in it, and with the
    # rain rule first it was filed as a gauge report -- the office's ice
    # accretion drawn in the same color as somebody's 2 inch rainfall
    # total. The qualifier always goes first; that is the whole discipline
    # this table runs on.
    ("SNOW", "winter"), ("SLEET", "winter"), ("ICE", "winter"),
    ("FREEZING", "winter"), ("BLIZZARD", "winter"), ("AVALANCHE", "winter"),
    ("WIND CHILL", "winter"), ("EXTREME COLD", "winter"),
    ("RAIN", "rain"),
)

# A magnitude that means something, per family, and what it is measured in.
# `floor` is the value at which a dot starts growing; below it every report
# draws at the base size, because a 0.75 in hailstone and a 1.00 in one should
# not differ by a factor the eye reads as important.
# The floors are SPC's severe criteria rather than round numbers: 1.00 in of
# hail and 58 mph (50 kt) of wind are the thresholds at which a report becomes
# a severe report, so they are also where the eye should start reading size as
# meaning something.
MAG_UNITS = {
    "hail": dict(unit="in", floor=1.00, big=2.00, fmt="{:.2f}"),
    "wind": dict(unit="mph", floor=58.0, big=75.0, fmt="{:.0f}"),
    "nonconv": dict(unit="mph", floor=58.0, big=75.0, fmt="{:.0f}"),
    "rain": dict(unit="in", floor=1.0, big=5.0, fmt="{:.2f}"),
    "winter": dict(unit="in", floor=1.0, big=12.0, fmt="{:.1f}"),
}

# SPC's own significant-severe thresholds. A report at or over one of these is
# drawn as a ring rather than a dot on every chart in the family, because "a
# 2.75 inch stone" and "a 1 inch stone" are not the same event and a size ramp
# alone does not say so at CONUS scale.
SIGNIFICANT = {"hail": 2.00, "wind": 75.0, "nonconv": 75.0}

# EF ratings, in the colors the damage-survey community draws them in.
EF_COLORS = {"EF0": "#8FD14F", "EF1": "#F4D03F", "EF2": "#F39C12",
             "EF3": "#E74C3C", "EF4": "#C0392B", "EF5": "#7B241C",
             "EFU": "#9AA3B4"}


def family(typetext, code=""):
    """The hazard family a report belongs to.

    Unknown text lands in "other" rather than being dropped: an office that
    starts reporting something new should show up on the map as a purple dot
    somebody asks about, not as silence.
    """
    t = str(typetext or "").upper()
    for needle, fam in _FAMILY_RULES:
        if needle in t:
            return fam
    if str(code or "").upper() == "T":
        return "torn"
    return "other"


def significant(rep):
    """Is this one of SPC's significant-severe reports?

    Tornadoes are the exception and are deliberately NOT judged here: an LSR
    carries no rating (the rating comes from a survey days later), so calling
    a tornado significant at report time would be inventing the EF number the
    DAT feed exists to supply.
    """
    thresh = SIGNIFICANT.get(rep.get("kind"))
    mag = rep.get("mag")
    return bool(thresh is not None and mag is not None and mag >= thresh)


# ===========================================================================
# THE COMMON RECORD
# ===========================================================================
# The offices type the unit themselves, so the same feed carries "MPH",
# "mph" and "Inch" in one day's reports. Folded to the suite's own spelling
# once, here, rather than at each of the places that prints one.
_UNIT_FOLD = {"MPH": "mph", "KTS": "kt", "KT": "kt", "INCH": "in",
              "INCHES": "in", "IN": "in", "F": "F", "M": "m"}


def fold_unit(u):
    return _UNIT_FOLD.get(str(u or "").strip().upper(), str(u or "").strip())


def norm(*, kind, when, lat, lon, mag=None, unit="", place="", county="",
         state="", wfo="", source="", text="", typetext="", feed="",
         ef="", injuries=None, deaths=None):
    """One report, in the shape every reader returns and every drawer expects.

    A dict rather than a namedtuple on purpose: this goes on the wire to the
    globe as JSON, and a tuple would have to be converted at the one place
    that is easiest to forget.
    """
    return {
        "kind": kind,                 # a HAZARDS key
        "when": when,                 # aware UTC datetime, or None
        "lat": float(lat), "lon": float(lon),
        "mag": mag,                   # float in `unit`, or None
        "unit": fold_unit(unit),
        "place": place, "county": county, "state": state,
        "wfo": wfo,                   # issuing office, 3 letters
        "source": source,             # who reported it (spotter, gauge, ...)
        "text": text,                 # the office's own remark
        "typetext": typetext,         # the NWS type string, unmodified
        "feed": feed,                 # which of SOURCES this came from
        "ef": ef,                     # DAT only: EF0..EF5, EFU, TSTM/Wind
        "injuries": injuries, "deaths": deaths,
    }


# ===========================================================================
# CACHE
# ===========================================================================
def _ttl(newest):
    """How long a fetch covering up to `newest` may be reused, in seconds.

    The window's own recency is what decides, because that is what decides
    whether the answer can still change. A day from last spring is finished and
    is cached for a month; the last six hours is being added to while you look
    at it and is cached for three minutes.
    """
    if newest is None:
        return 300.0
    age_h = (datetime.now(timezone.utc) - newest).total_seconds() / 3600.0
    if age_h < 6:
        return 180.0            # still coming in
    if age_h < 48:
        return 900.0            # offices are still correcting it
    if age_h < 24 * 21:
        return 6 * 3600.0       # surveys and revisions for about three weeks
    return 30 * 24 * 3600.0     # settled


def _as_utc(d):
    """A date or datetime as an aware UTC datetime. The DAT feed is addressed
    by calendar day and the cache reasons in instants; this is the one place
    the two meet."""
    if isinstance(d, datetime):
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def _cache_path(tag):
    return os.path.join(CACHE_DIR, tag + ".json")


def _cache_read(tag, newest):
    path = _cache_path(tag)
    try:
        age = time.time() - os.path.getmtime(path)
    except OSError:
        return None
    if age > _ttl(newest):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _cache_write(tag, payload):
    path = _cache_path(tag)
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
        os.replace(tmp, path)
    except OSError:
        pass                      # a cache that cannot be written is not fatal


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ") if dt else ""


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def _pack(reps):
    """Reports -> JSON-safe rows, for the cache and for the wire."""
    out = []
    for r in reps:
        row = dict(r)
        row["when"] = _iso(r.get("when"))
        out.append(row)
    return out


def _unpack(rows):
    out = []
    for row in rows or ():
        rep = dict(row)
        rep["when"] = _parse_iso(row.get("when"))
        out.append(rep)
    return out


# ===========================================================================
# FEED 1 — IEM's Local Storm Report archive
# ===========================================================================
def fetch_lsr(start, end, states=None, timeout=60):
    """Every NWS Local Storm Report between two aware UTC datetimes.

    `states` is an optional list of two-letter abbreviations; the server does
    that filter, which matters for a long window over one state. Everything
    else is filtered here, where the family rules live.

    An empty list is a legitimate answer — most hours of most days have no
    reports anywhere — and is cached like any other.
    """
    tag = (f"lsr_{start:%Y%m%d%H%M}_{end:%Y%m%d%H%M}"
           f"_{'-'.join(sorted(states)) if states else 'all'}")
    hit = _cache_read(tag, end)
    if hit is not None:
        return _unpack(hit)

    params = {"sts": _iso(start), "ets": _iso(end)}
    if states:
        params["states"] = ",".join(sorted(states))
    try:
        r = requests.get(IEM_LSR, params=params, headers=HEADERS,
                         timeout=timeout)
        r.raise_for_status()
        feats = r.json().get("features") or []
    except Exception as e:                                 # noqa: BLE001
        log.warning("LSR fetch failed (%s: %s)", type(e).__name__, e)
        return []

    out = []
    for f in feats:
        p = f.get("properties") or {}
        geom = f.get("geometry") or {}
        coords = geom.get("coordinates") or []
        try:
            lon, lat = float(coords[0]), float(coords[1])
        except (IndexError, TypeError, ValueError):
            continue
        # (0, 0) is the placeholder for a report nobody could locate. It is
        # not a report in the Gulf of Guinea.
        if lat == 0.0 and lon == 0.0:
            continue
        typetext = str(p.get("typetext") or "")
        kind = family(typetext, p.get("type"))
        mag = p.get("magf")
        try:
            mag = float(mag) if mag not in (None, "") else None
        except (TypeError, ValueError):
            mag = None
        out.append(norm(
            kind=kind, when=_parse_iso(p.get("valid")), lat=lat, lon=lon,
            mag=mag, unit=str(p.get("unit") or ""),
            place=str(p.get("city") or ""), county=str(p.get("county") or ""),
            state=str(p.get("state") or p.get("st") or ""),
            wfo=str(p.get("wfo") or ""), source=str(p.get("source") or ""),
            text=str(p.get("remark") or ""), typetext=typetext, feed="lsr"))
    out.sort(key=lambda r: (r["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, _pack(out))
    return out


# ===========================================================================
# FEED 2 — SPC's filtered convective-day reports
# ===========================================================================
# The sections are concatenated into ONE csv with their own header rows, and a
# section with no reports is omitted entirely — so the current section has to
# be tracked by its header, never by position. (severe_verify.py learned this
# the same way and keeps its own copy of the rule for its own bank; this is
# the full-record reader, which keeps the time, magnitude, county and remark
# that one throws away.)
_SPC_SECTION = {"F_Scale": "torn", "Size": "hail", "Speed": "wind"}
_SPC_UNIT = {"torn": "", "hail": "in", "wind": "mph"}
_SPC_TYPETEXT = {"torn": "TORNADO", "hail": "HAIL", "wind": "TSTM WND"}


def spc_day(when=None):
    """The convective day containing `when`: SPC's 12Z-to-12Z window.

    Returns the DATE the window is filed under, which is the date it starts
    on. 06Z on the 20th belongs to the 19th's convective day, and getting
    that backwards silently asks for the wrong file.
    """
    when = when or datetime.now(timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return (when - timedelta(hours=12)).date()


def fetch_spc(day, timeout=30):
    """SPC's filtered tornado/hail/wind reports for one convective day.

    `day` is the date the 12Z window starts on (see `spc_day`). A day SPC has
    not posted yet returns an empty list, which is also what a genuinely quiet
    day returns — the difference does not matter to anything that draws them.
    """
    tag = f"spc_{day:%Y%m%d}"
    window_end = datetime(day.year, day.month, day.day, 12,
                          tzinfo=timezone.utc) + timedelta(days=1)
    hit = _cache_read(tag, min(window_end, datetime.now(timezone.utc)))
    if hit is not None:
        return _unpack(hit)

    url = SPC_REPORTS.format(ymd=day.strftime("%y%m%d"))
    try:
        r = requests.get(url, headers=HEADERS, timeout=timeout)
    except Exception as e:                                 # noqa: BLE001
        log.warning("SPC reports %s fetch failed (%s: %s)",
                    day, type(e).__name__, e)
        return []
    if r.status_code != 200 or "Time" not in r.text[:200]:
        return []

    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    out, section = [], None
    for row in csv.reader(io.StringIO(r.text)):
        if not row or len(row) < 7:
            continue
        if row[0] == "Time":
            section = _SPC_SECTION.get(row[1].strip())
            continue
        if section is None:
            continue
        try:
            lat, lon = float(row[5]), float(row[6])
        except (ValueError, IndexError):
            continue
        if lat == 0.0 and lon == 0.0:
            continue
        # Column 0 is HHMM in UTC. Anything before 1200 belongs to the SECOND
        # calendar day of the window — the whole point of a convective day.
        when = None
        try:
            hhmm = int(str(row[0]).strip())
            hh, mm = divmod(hhmm, 100)
            when = base + timedelta(hours=hh, minutes=mm,
                                    days=1 if hh < 12 else 0)
        except (ValueError, TypeError):
            pass
        # Magnitude: hail in HUNDREDTHS of an inch, wind in knots or mph
        # depending on the row's own suffix, and a tornado's F-scale column
        # carries "UNK" more often than a number.
        mag = None
        raw = str(row[1]).strip()
        if section == "hail":
            try:
                mag = float(raw) / 100.0
            except ValueError:
                mag = None
        elif section == "wind":
            try:
                mag = float(raw.rstrip("G").strip())
            except ValueError:
                mag = None
        out.append(norm(
            kind=section, when=when, lat=lat, lon=lon, mag=mag,
            unit=_SPC_UNIT[section], place=str(row[2]).strip(),
            county=str(row[3]).strip(), state=str(row[4]).strip(),
            text=str(row[7]).strip() if len(row) > 7 else "",
            typetext=_SPC_TYPETEXT[section], source="SPC filtered",
            feed="spc", ef=raw if section == "torn" and raw != "UNK" else ""))
    out.sort(key=lambda r: (r["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, _pack(out))
    return out


# ===========================================================================
# FEED 3 — the NWS Damage Assessment Toolkit
# ===========================================================================
def _arcgis_query(base, layer, date_field, start, end, order="objectid",
                  timeout=90):
    """Every feature in [start, end) on one ArcGIS layer, paged.

    Shared by both survey feeds, because both are ArcGIS and the paging is
    the fiddly part: the server answers at most maxRecordCount rows and sets
    exceededTransferLimit when it has truncated, but the flag is absent on
    some server versions — and a full page is the normal way a truncated
    answer looks. One outbreak survey is several thousand points, so getting
    this wrong loses most of an event silently.

    `date_field` rather than a constant because the layers do not agree on
    the spelling: the DAT calls it stormdate, and the NTP's own tornado and
    downburst layers call it Date_ and Date respectively.
    """
    where = (f"{date_field} >= DATE '{start:%Y-%m-%d}' "
             f"AND {date_field} < DATE '{end:%Y-%m-%d}'")
    out, offset = [], 0
    while True:
        params = {"where": where, "outFields": "*", "f": "geojson",
                  "returnGeometry": "true", "outSR": 4326,
                  "resultRecordCount": DAT_PAGE, "resultOffset": offset,
                  "orderByFields": order}
        try:
            r = requests.get(f"{base}/{layer}/query", params=params,
                             headers=HEADERS, timeout=timeout)
            r.raise_for_status()
            body = r.json()
        except Exception as e:                             # noqa: BLE001
            log.warning("survey layer %s fetch failed (%s: %s)",
                        layer, type(e).__name__, e)
            break
        feats = body.get("features") or []
        out.extend(feats)
        if not feats or (len(feats) < DAT_PAGE
                         and not body.get("exceededTransferLimit")):
            break
        offset += len(feats)
        if offset > 60000:
            log.warning("survey layer %s: stopping at %d rows", layer, offset)
            break
    return out


def _dat_query(layer, start, end, timeout=90):
    return _arcgis_query(DAT_BASE, layer, "stormdate", start, end,
                         timeout=timeout)


def _epoch_ms(v):
    try:
        return datetime.fromtimestamp(float(v) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def fetch_dat(start, end, timeout=90):
    """Damage survey points for storms in [start, end) — one per rated
    structure, carrying what was hit and how hard.

    The window is on the STORM date, not the survey date: a survey filed on
    Thursday for Monday's tornado belongs to Monday, which is the day anybody
    asking about it has in mind.
    """
    tag = f"dat_{start:%Y%m%d}_{end:%Y%m%d}"
    hit = _cache_read(tag, _as_utc(end))
    if hit is not None:
        return _unpack(hit)

    out = []
    for f in _dat_query(DAT_POINTS, start, end, timeout=timeout):
        p = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        try:
            lon, lat = float(coords[0]), float(coords[1])
        except (IndexError, TypeError, ValueError):
            continue
        # ONE BUCKET FOR UNRATED. The toolkit writes an unrated survey as
        # "N/A", as an empty string, and as nothing at all, and a legend
        # built from the raw values grew an "N/A" row and an "EFU" row that
        # meant the same thing. "TSTM/Wind" is NOT folded in -- it is a
        # real answer (straight-line wind, surveyed and not a tornado), not
        # a missing one.
        ef = str(p.get("efscale") or "").strip()
        if ef.upper() in ("", "N/A", "NA", "UNKNOWN", "UNK", "EFU"):
            ef = "EFU"
        # A survey point is a WIND point unless the rating says tornado. The
        # DAT rates straight-line damage too ("TSTM/Wind"), and filing that
        # under tornadoes would put a red dot on every downburst in the
        # country.
        kind = "torn" if ef.upper().startswith("EF") else "wind"
        try:
            mag = float(p.get("windspeed"))
        except (TypeError, ValueError):
            mag = None
        bits = [b for b in (p.get("damage_txt"), p.get("dod_txt")) if b]
        out.append(norm(
            kind=kind, when=_epoch_ms(p.get("stormdate")), lat=lat, lon=lon,
            mag=mag, unit="mph" if mag is not None else "",
            wfo=str(p.get("office") or ""), source="NWS damage survey",
            text=" · ".join(bits + ([str(p["comments"])]
                                    if p.get("comments") else [])),
            typetext=str(p.get("damage_txt") or "DAMAGE SURVEY"),
            feed="dat", ef=ef,
            injuries=p.get("injuries"), deaths=p.get("deaths")))
    out.sort(key=lambda r: (r["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, _pack(out))
    return out


def fetch_dat_tracks(start, end, timeout=90):
    """Surveyed tornado paths for storms in [start, end).

    A track is a different object from a report — it has a length, a width, a
    rating and two ends — so it comes back in its own shape rather than being
    forced into `norm`. The charts draw it as a line; the globe draws it as a
    polyline with the same EF color.
    """
    tag = f"dattrk_{start:%Y%m%d}_{end:%Y%m%d}"
    hit = _cache_read(tag, _as_utc(end))
    if hit is not None:
        for t in hit:
            t["when"] = _parse_iso(t.get("when"))
        return hit

    out = []
    for f in _dat_query(DAT_TRACKS, start, end, timeout=timeout):
        p = f.get("properties") or {}
        geom = f.get("geometry") or {}
        path = geom.get("coordinates") or []
        if geom.get("type") == "MultiLineString":
            path = [pt for seg in path for pt in seg]
        path = [[float(c[0]), float(c[1])] for c in path
                if isinstance(c, (list, tuple)) and len(c) >= 2]
        if len(path) < 2:
            continue
        ef = str(p.get("efscale") or "").strip()
        if ef.upper() in ("", "N/A", "NA", "UNKNOWN", "UNK"):
            ef = "EFU"

        def _num(key):
            try:
                return float(p.get(key))
            except (TypeError, ValueError):
                return None

        out.append({
            "ef": ef, "efnum": p.get("efnum"),
            "when": _epoch_ms(p.get("stormdate")),
            "path": path,
            "length_mi": _num("length"), "width_yd": _num("width"),
            "maxwind": _num("maxwind"),
            "injuries": p.get("injuries"), "deaths": p.get("fatalities"),
            "wfo": str(p.get("wfo") or ""),
            "text": str(p.get("comments") or ""),
        })
    out.sort(key=lambda t: (t["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, [dict(t, when=_iso(t["when"])) for t in out])
    return out


# ===========================================================================
# FEED 4 — the Northern Tornadoes Project (Canada)
# ===========================================================================
def _ef_word(value):
    """The NTP stores a rating as a NUMBER (0..5) where the DAT stores a
    string ("EF1"). Folded to the DAT's spelling here so one set of colors,
    one legend and one sort order serve both — a Canadian EF2 and an
    American EF2 are the same rating and must not draw differently."""
    try:
        return f"EF{int(value)}"
    except (TypeError, ValueError):
        return "EFU"


def fetch_ntp(start, end, timeout=90):
    """Canadian damage surveys — rated tornado points and the downbursts the
    project surveys alongside them.

    Surveys, not reports: the NTP publishes a verified event days to weeks
    after it happened, so asking this for the last six hours is a reasonable
    thing to do and an empty answer is the reasonable reply.

    ONE CAVEAT WORTH KNOWING, because it will look like a bug otherwise:
    every NTP record is stamped at 12:00 UTC on its CALENDAR date, not at
    the time the tornado happened. The feed simply does not publish a time.
    So a Canadian tornado at 02Z on the 14th is filed by the NTP under the
    14th, while the same storm's American reports would be filed under the
    13th's convective day — and a cross-border chart of one squall line can
    show the two countries' halves a day apart.

    Not corrected here, and deliberately: shifting a record to the
    convective day it "probably" belongs to would mean inventing an event
    time the survey never claimed. The stamp is what the NTP published.
    """
    tag = f"ntp_{start:%Y%m%d}_{end:%Y%m%d}"
    hit = _cache_read(tag, _as_utc(end))
    if hit is not None:
        return _unpack(hit)

    out = []
    for spec in NTP_LAYERS.values():
        for f in _arcgis_query(NTP_BASE, spec["layer"], spec["date"],
                               start, end, timeout=timeout):
            p = f.get("properties") or {}
            coords = (f.get("geometry") or {}).get("coordinates") or []
            try:
                lon, lat = float(coords[0]), float(coords[1])
            except (IndexError, TypeError, ValueError):
                continue
            ef = _ef_word(p.get("EF_Rating"))
            out.append(norm(
                kind=spec["kind"],
                when=_epoch_ms(p.get(spec["date"])),
                lat=lat, lon=lon, ef=ef,
                place=str(p.get("Event_Name") or ""),
                source="Northern Tornadoes Project survey",
                typetext=("TORNADO" if spec["kind"] == "torn"
                          else "DOWNBURST"),
                text=str(p.get("Event_Name") or ""), feed="ntp"))
    out.sort(key=lambda r: (r["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, _pack(out))
    return out


def fetch_ntp_tracks(start, end, timeout=90):
    """Surveyed Canadian tornado paths — the NTP's damage centrelines.

    The rating lives on the WORST-DAMAGE POINT layer rather than on the
    centreline, so it is joined here by event name and date. A track whose
    point cannot be found keeps EFU rather than being dropped: the path was
    surveyed and drawn, and refusing to show it because the join missed
    would lose a real tornado to a bookkeeping detail.
    """
    tag = f"ntptrk_{start:%Y%m%d}_{end:%Y%m%d}"
    hit = _cache_read(tag, _as_utc(end))
    if hit is not None:
        for t in hit:
            t["when"] = _parse_iso(t.get("when"))
        return hit

    rated = {}
    for r in fetch_ntp(start, end, timeout=timeout):
        if r["kind"] == "torn" and r.get("place"):
            key = (r["place"], r["when"].date() if r["when"] else None)
            rated[key] = r.get("ef") or "EFU"

    out = []
    for f in _arcgis_query(NTP_BASE, NTP_TRACKS["layer"], NTP_TRACKS["date"],
                           start, end, timeout=timeout):
        p = f.get("properties") or {}
        geom = f.get("geometry") or {}
        path = geom.get("coordinates") or []
        if geom.get("type") == "MultiLineString":
            path = [pt for seg in path for pt in seg]
        path = [[float(c[0]), float(c[1])] for c in path
                if isinstance(c, (list, tuple)) and len(c) >= 2]
        if len(path) < 2:
            continue
        when = _epoch_ms(p.get(NTP_TRACKS["date"]))
        name = str(p.get("Event_Name") or "")
        out.append({
            "ef": rated.get((name, when.date() if when else None), "EFU"),
            "when": when, "path": path,
            # Shape__Length_2 is the path in METRES on this service; the
            # charts and the readout talk in miles, like the DAT's own
            # `length`.
            "length_mi": (float(p["Shape__Length_2"]) / 1609.344
                          if p.get("Shape__Length_2") else None),
            "width_yd": None, "maxwind": None,
            "injuries": None, "deaths": None, "wfo": "NTP",
            "text": name,
        })
    out.sort(key=lambda t: (t["when"] or datetime.min.replace(
        tzinfo=timezone.utc)))
    _cache_write(tag, [dict(t, when=_iso(t["when"])) for t in out])
    return out


def tracks(source, start, end):
    """Surveyed damage paths from whichever feed has them.

    ONE DOOR, like `reports`. A chart or the globe asks for tracks over a
    window and does not have to know that the United States publishes them
    through an ArcGIS service run by the NWS and Canada through one run by a
    university. A feed with no tracks answers with none rather than raising:
    the live report feeds are not wrong to have none, they are simply not
    surveys.
    """
    s0 = start.date() if isinstance(start, datetime) else start
    s1 = (end.date() if isinstance(end, datetime) else end) + timedelta(days=1)
    if source == "ntp":
        return fetch_ntp_tracks(s0, s1)
    if source in ("dat", "lsr", "spc"):
        return fetch_dat_tracks(s0, s1)
    return []


# ===========================================================================
# ONE DOOR
# ===========================================================================
def reports(source="lsr", start=None, end=None, kinds=None, states=None,
            extent=None, min_mag=None):
    """Reports from `source`, filtered the way a chart or the globe wants them.

    `start`/`end` are aware UTC datetimes; for the SPC feed they are widened to
    whole convective days, because that is the only unit it publishes.
    `kinds` is a list of HAZARDS keys, `extent` a [W, E, S, N] box, `min_mag` a
    floor applied ONLY to families that have a meaningful magnitude — a floor
    of 1.0 must not silently delete every tornado report, none of which carry
    one.
    """
    end = end or datetime.now(timezone.utc)
    start = start or (end - timedelta(hours=24))
    if source == "spc":
        reps = []
        # `end` is EXCLUSIVE, and on this feed that matters more than usual:
        # a window ending at exactly 12Z lands on the boundary between two
        # convective days, and asking spc_day() about it returns the one that
        # has only just begun. A whole extra day of reports arrives, every
        # one of them outside the window -- which is how a 19 May chart came
        # to say its reports ran to the 21st.
        day, last = spc_day(start), spc_day(end - timedelta(seconds=1))
        while day <= last:
            reps.extend(fetch_spc(day))
            day += timedelta(days=1)
    elif source == "dat":
        reps = fetch_dat(start.date(), end.date() + timedelta(days=1))
    elif source == "ntp":
        reps = fetch_ntp(start.date(), end.date() + timedelta(days=1))
    else:
        reps = fetch_lsr(start, end, states=states)

    out = []
    want = set(kinds) if kinds else None
    for r in reps:
        if want is not None and r["kind"] not in want:
            continue
        # THE WINDOW, ON EVERY SOURCE. Only the LSR feed is windowed by the
        # server; SPC publishes whole convective days and the DAT is asked by
        # calendar date, so both hand back reports either side of what was
        # asked for. A report with no time at all is kept -- it is a real
        # report somebody could not time, and dropping it would be inventing
        # a reason it did not happen.
        when = r.get("when")
        if when is not None and not (start <= when < end):
            continue
        if states and r.get("state") and r["state"] not in states:
            continue
        if extent is not None and not in_box(r["lon"], r["lat"], extent):
            continue
        if min_mag is not None and r["kind"] in MAG_UNITS:
            if r.get("mag") is None or r["mag"] < min_mag:
                continue
        out.append(r)
    return out


def in_box(lon, lat, extent):
    """Is (lon, lat) inside [W, E, S, N] — INCLUDING a box that wraps the
    antimeridian?

    This is not a nicety here. Alaska reports at -171 and Guam at +146 in the
    same feed, so any view that holds both has W > E, and the obvious
    `w <= lon <= e` is False for every point in it. fb_gfsbox learned the same
    lesson on fetch boxes; this is the drawing side of it.
    """
    w, e, s, n = extent
    if not (s <= lat <= n):
        return False
    if w <= e:
        return w <= lon <= e
    return lon >= w or lon <= e


def tally(reps):
    """{family: count} plus 'total' and 'sig' — what every legend and title
    line on these products needs, counted once."""
    out = {k: 0 for k in HAZARDS}
    sig = 0
    for r in reps:
        out[r["kind"]] = out.get(r["kind"], 0) + 1
        if significant(r):
            sig += 1
    out["total"] = len(reps)
    out["sig"] = sig
    return out


def span(reps):
    """(first, last) report time in a set, or (None, None). What a chart's
    'valid' line says, taken from the data rather than from the request —
    a 24 h window with three reports in one hour should say so."""
    times = sorted(r["when"] for r in reps if r.get("when"))
    return (times[0], times[-1]) if times else (None, None)
