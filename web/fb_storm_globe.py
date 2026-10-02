#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Every live tropical system on one globe — the storm picker as DATA.

Why this exists
---------------
Picking a storm used to be a dropdown: two feeds merged into a flat list of
ids, and you chose one by reading "WP092026" off a menu. That works and it
tells you nothing. Which of those is the one bearing down on Luzon, which is
a fish, which two are close enough to be doing the Fujiwhara — a list cannot
say, and a forecaster answers those questions by LOOKING.

So the same globe the Mesoanalysis tab flies (gui_web/meso_globe.html: spin
the sphere, scroll to zoom — it stays the globe, N/S for the polar discs,
the state maps' terrain under everything) gets a second kind of payload. Every live
system in every basin lands on it at once — position, best track behind it,
the official forecast ahead, the cone, the guidance spread, the wind field's
own footprint — over an environment fill you can switch, with genesis areas
where nothing is spinning yet. Click a storm and the launcher's rows aim at
it. The map IS the picker.

The split is fb_meso_web's founding rule, unchanged: Python computes and
ships geometry, the browser draws. Nothing here rasterizes anything.

One body of meteorology
-----------------------
Nothing in this file re-derives science that already exists in the suite:

  * the storm feeds        tc_discussion.list_active_storms (NHC) and
                           sat_tcweb.active_storms (NRL/JTWC, invests too)
  * decks and their parse  tc_discussion.fetch_bdeck / fetch_adeck /
                           spliced_adeck / parse_atcf / official_forecast
  * intensity colors       fb_track_web.category — the same Saffir-Simpson
                           fills the drawn spaghetti maps give their dots
  * the cone               NHC's own GIS polygon when the storm has one
  * genesis areas          NHC's gtwo_shapefiles.zip, the same source
                           tropical_outlook_atl reads (all basins here),
                           with the outlook's own words for each area out
                           of the same zip
  * JTWC suspect areas     fb_jtwc_stwa, the ABPW10/ABIO10 reader the West
                           Pacific outlook chart draws its rings from
  * deep-layer shear       tropical_shear_atl.fetch_gfs_shear on a world
                           extent, binned on tc_diagnostics._SHEAR_BINS —
                           the identical favorability ladder the per-storm
                           shear trend and the basin shear maps use
  * SST                    atl_sst_currents.fetch_oisst, painted through
                           weather_maps' ga_temp colormap on that product's
                           own normalization
  * SST anomaly            fb_oisst.anomaly — the same OISST analysis minus
                           the same 1991-2020 normals the Tropical tab's
                           anomaly chart draws, so the sphere and the chart
                           cannot disagree about today's departure
  * ocean heat potential   ocean_heat.fetch — TCHP and the 26 C isotherm
                           depth from the Navy's ESPC-D-V02 3-D analysis,
                           45S-45N (outside that it is zero by definition)
  * dust                   fb_gfsbox.aerosol on GEFS-Aerosols, addressed by
                           GRIB constituent: the Saharan Air Layer, and
                           every other dust plume the season has

What the page gets
------------------
    payload["storms"]   one entry per live system: where it is, what it is,
                        its history, its official forecast, its cone, its
                        guidance members, its 34/50/64 kt wind radii
    payload["gtwo"]     NHC genesis areas (2-day and 7-day) and 0% points,
                        and under "text" what the outlook SAYS about each
                        numbered area -- the page shows it on a click
    payload["jtwc"]     JTWC's suspect areas (LOW/MEDIUM/HIGH, 24 h) as
                        rings, each with its bulletin paragraph, and under
                        "alerts" the Formation Alert box on any HIGH one
    payload["tiles"]    the environment fills, each tagged `layer` so the
                        viewer paints ONE of them and the toggles switch
    payload["meta"]     title/source/valid, the terrain base, and the flag
                        that tells the viewer to show ground where no tile
                        answers (a storm map is not a field map: bare ocean
                        is the normal case, not a hole in the analysis)

    python fb_storm_globe.py <out_dir> [--no-env] [--quick]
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

import concurrent.futures
import io
import logging
import math
import os
import re
import zipfile
from datetime import datetime, timedelta, timezone

import numpy as np

import fb_jtwc_stwa
import fb_meso_web
import fb_web_assets

logger = logging.getLogger(__name__)

# The world the globe opens on. The blend products run to +/-89.5; a storm
# map has nothing to say above 60 either way, but the TILE still ships the
# whole band the fills cover so spinning to a pole shows ocean rather than
# an edge.
WORLD = (-180.0, 180.0, -80.0, 80.0)

# How far back the best track is drawn, and how far ahead the official
# forecast runs. Five days each way is the NHC advisory's own horizon.
HISTORY_H = 120
FORECAST_H = 120
# ...and a best track whose NEWEST fix is nowhere near the storm the feed
# is reporting belongs to some earlier system. Invest numbers recycle all
# season and the b-deck is not cleared between them: WP912026 on 2026-09-21
# served 91W from August, and joining that deck's last fix (20.2N 167.4E,
# 26 Aug) to today's invest near Guam drew a 1,500 nm "track" across the
# map. Measured against the FEED'S fix (_bdeck_is_another_storm): a deck
# one cycle behind a 50 kt storm is 300 nm back, a different storm is
# usually thousands.
BDECK_MAX_LAG_H = 48.0
BDECK_MAX_LAG_NM = 600.0

# HOW OLD A FORECAST MAY BE AND STILL BE A FORECAST.
#
# The bug this exists to stop, seen live on AL042026 DOLLY: NHC had stopped
# advising it (a remnant low, carried only by the NRL feed), so the newest
# OFCL in its a-deck was the FINAL advisory and `<sid>_5day_latest.zip` was
# the last cone ever drawn for it. Both were served as current -- a forecast
# track and a cone sitting eleven degrees of longitude behind a storm that
# had gone on without them. Nothing in the payload said they were old.
#
# Warnings run on a six-hourly cycle and post a few hours behind it, so
# twelve hours is two cycles of slack. Past that a forecast is history, and
# a map that draws history as a forecast is worse than one that draws
# neither.
FORECAST_MAX_AGE_H = 12.0
# Guidance gets longer: an a-deck mirror genuinely lags, the plume is
# labeled with its own cycle in the readout, and a spread one cycle back is
# still the spread. A DAY back it is not.
GUIDANCE_MAX_AGE_H = 24.0
# And a geometric backstop for what the clock cannot catch. Whatever the
# cycle stamps say, a forecast whose hour-0 position is nowhere near the
# storm's current fix does not describe this storm's future -- that is the
# shape the Dolly bug actually took on screen.
FORECAST_ANCHOR_NM = 180.0

# ---------------------------------------------------------------------------
# The cone, when NHC does not hand us one.
#
# For AL/EP/CP the authoritative cone is NHC's own polygon out of the
# [storm]_5day_latest.zip and that is what ships. These radii exist for the
# JTWC basins, which publish no cone GIS at all, and for the rare NHC storm
# whose zip is missing.
#
# They are NOMINAL 2/3-probability track-error circles, and the viewer labels
# any cone built from them "approx." for exactly that reason: the real tables
# are re-derived every season from the previous five years of verification,
# and a swept circle drawn from last season's numbers must never be read as
# the official product. The shape is right; the season is not pinned.
_CONE_NM = {
    "AL": {12: 26, 24: 41, 36: 55, 48: 69, 60: 86, 72: 102, 96: 148, 120: 200},
    "EP": {12: 25, 24: 38, 36: 51, 48: 64, 60: 78, 72: 90, 96: 128, 120: 165},
    "CP": {12: 25, 24: 38, 36: 51, 48: 64, 60: 78, 72: 90, 96: 128, 120: 165},
    # JTWC's basins, off its own annual verification summaries.
    "WP": {12: 30, 24: 52, 36: 74, 48: 96, 72: 138, 96: 190, 120: 240},
    "IO": {12: 32, 24: 58, 36: 82, 48: 106, 72: 152, 96: 205, 120: 260},
    "SH": {12: 32, 24: 58, 36: 82, 48: 106, 72: 152, 96: 205, 120: 260},
}

# How a guidance aid is CLASSIFIED for drawing.
#
# A hardcoded whitelist of model names was the first cut and it was wrong:
# the public a-deck mirror for the JTWC basins carries no AVNO, no EMX and no
# OFCL at all -- what it carries is the GEFS, NAVGEM and CMC ensembles
# (AP01..AP30, NP01..NP20, CP01..CP20 plus their AC00/CC00/NC00 controls),
# their means, and a handful of deterministic aids. A whitelist drew nothing
# for a West Pacific typhoon while a genuine 70-member plume sat in the file.
#
# So the rule is structural instead. ATCF numbers ensemble members in the last
# two characters of the tech id, which is a convention every producer follows
# and which no deterministic aid uses (COAMPS-TC's CHP2..CHP7 nests are three
# letters and one digit, and stay deterministic where they belong).
_ENS_RE = re.compile(r"^[A-Z]{2}\d{2}$")
# Averages of the members above. They are not independent forecasts -- this is
# the same exclusion tc_discussion.guidance_spread makes when it measures
# spread -- so they are drawn as their own heavier class rather than counted
# among the members.
CONSENSUS_TECHS = frozenset((
    "AEMN", "CEMN", "NEMN", "EEMN", "TVCN", "TVCE", "TVCX", "HCCA",
    "IVCN", "IVDR", "GFEX", "CONU", "TCOA", "TCOE",
))
OFFICIAL_TECHS = frozenset(("OFCL", "OFCI", "JTWC"))
# The analysis, not a forecast: CARQ is where the storm IS at the cycle, and
# drawing it as a guidance line puts a one-point "member" on every storm.
SKIP_TECHS = frozenset(("CARQ", "BEST", "WRNG"))


def _tech_kind(tech):
    """'ens' | 'cons' | 'det' for a guidance aid, or None to skip it."""
    if tech in SKIP_TECHS or tech in OFFICIAL_TECHS:
        return None
    if tech in CONSENSUS_TECHS:
        return "cons"
    if _ENS_RE.match(tech):
        return "ens"
    return "det"


# WHO WRITES ABOUT A SYSTEM, by basin.
#
# Not "which feed did we find it in", which is what the first cut recorded
# and which is wrong for a whole class of systems: the NRL worldwide list
# carries Atlantic and East Pacific invests, and it carries storms NHC has
# stopped advising (AL042026 DOLLY, a remnant low). Tagging those from the
# feed made the map offer to fetch a JTWC warning for a system in the
# Caribbean.
#
# Warning responsibility is geography. NHC/Miami has the Atlantic and the
# East Pacific; CPHC/Honolulu has the Central Pacific east of the dateline
# from 140W (its own outlook, TWOCP, is a different product from Miami's);
# JTWC/Pearl Harbor has everything west and south.
WARNING_AGENCY = {"AL": "NHC", "EP": "NHC", "CP": "CPHC",
                  "WP": "JTWC", "IO": "JTWC", "SH": "JTWC"}


def warning_agency(basin):
    """The office with warning responsibility for `basin`, or "" if the
    basin is not one we know — in which case the caller says "the warning
    agency" rather than naming the wrong one."""
    return WARNING_AGENCY.get((basin or "").strip().upper(), "")


_HDRS = {"User-Agent": "FrostByte/1.0"}


def _f(v, nd=2):
    """A finite float rounded for the wire, or None. Every number in this
    payload goes through here: a NaN that reaches JSON becomes the literal
    NaN, which is not JSON and takes the whole page down with it."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(x):
        return None
    return round(x, nd)


def _unwrap(pts):
    """Put a track in one continuous longitude frame.

    Same rule fb_track_web._unwrap applies and for the same reason: ATCF
    stores East longitude past the dateline as (E - 360), so a West Pacific
    track drawn raw stretches a line clear across the map. Each step is
    pulled to within 180 degrees of the one before it.

    The globe then re-wraps for drawing (strokePts breaks a flat-mode line
    at the antimeridian and the sphere has no seam at all), so what matters
    here is only that consecutive points stay neighbors.
    """
    out, prev = [], None
    for lon, lat in pts:
        if lon is None or lat is None:
            continue
        v = float(lon)
        if prev is not None:
            while v - prev > 180.0:
                v -= 360.0
            while prev - v > 180.0:
                v += 360.0
        prev = v
        out.append([round(v, 2), round(float(lat), 2)])
    return out


# ---------------------------------------------------------------------------
# WHAT IS ALIVE
# ---------------------------------------------------------------------------
# NRL's classes for a system nobody is warning on. A storm under warning is
# typed by its intensity (TD/TS/HU/TY/STY); these are what is left when the
# warnings stop -- a disturbance, a bare low, an extratropical or dissipating
# remnant. MD (monsoon depression) is deliberately absent: it is a shape the
# feed uses for live invests, not a death certificate.
NOT_WARNED_CLS = ("DB", "LO", "EX", "DS")

# A system or forecast point that is no longer a tropical cyclone: the ATCF storm
# types tropical_core.POST_TROPICAL_TYPES names (mirrored, not imported -- that module
# drags cartopy in), plus NHC's CurrentStorms class for a post-tropical advisory
# ("PTC": Gonzalo AL072026's final advisory came through as PTC 35 kt). The globe
# draws them the way the cone charts and NHC's own map do: hollow -- white, with
# the category color on the rim.
POST_TROP_TYPES = frozenset({"EX", "ET", "PT", "LO", "WV", "DB", "IN", "DS", "MD"})
POST_TROP_CLS = frozenset({"PTC", "PT", "EX", "LO", "DS"})
# Subtropical: ATCF SD/SS, NHC's STD/STS. Drawn half-filled -- a hybrid, between
# the solid tropical stamp and the hollow post-tropical one.
SUBTROP_TYPES = frozenset({"SD", "SS"})
SUBTROP_CLS = frozenset({"STD", "STS", "SD", "SS"})


def is_advised(system):
    """Is any agency still warning on this system?

    The bug this answers, seen live on AL042026 DOLLY: NHC had issued its
    final advisory AND taken down the 30% regeneration area, so she had no
    NHC product of any kind -- and the map still drew her at 30 kt beside
    Edouard, on the strength of NRL's tcweb catalog alone. A remnant that
    might come back is what the GENESIS layer is for; one that NHC has
    stopped writing about at all is neither a storm nor a genesis area, and
    drawing it as the former is the map claiming something nobody said.

    An invest is never "advised" in this sense and is not judged here: it is
    a genesis candidate with its own layer and its own toggle. Whether an
    agency is still WATCHING it is drop_unnamed_invests's question.

    For AL/EP/CP the test is authoritative — NHC's CurrentStorms IS the list
    of systems being advised, so a system that reached us only through the
    NRL mirror is one NHC has dropped. The JTWC basins have no equivalent
    warning feed on this path, so they fall back to NRL's own class, which
    is a weaker signal: it reads the storm rather than the warning.
    """
    if system.get("invest"):
        return True
    if (system.get("basin") or "").upper() in ("AL", "EP", "CP"):
        return (system.get("feed") or "") == "NHC"
    return (system.get("cls") or "").upper() not in NOT_WARNED_CLS


def active_systems(timeout=25, advised_only=True):
    """Every live system worldwide, in one shape.

    The same two feeds the dropdown picker merges — NHC's CurrentStorms for
    AL/EP/CP (with intensity, pressure and motion) and the NRL tcweb
    worldwide list for WP/IO/SH and the invests — with NHC winning any
    duplicate, because on its own basins NHC is the analysis and tcweb is a
    satellite catalog that mirrors it.

    Returns a list of dicts. `invest` is the 90-series flag the launcher
    already keys on: TC Discussion covers named systems but not invests, and
    the viewer greys an invest's pick accordingly.
    """
    out, seen = [], set()
    try:
        import tc_discussion
        for s in (tc_discussion.list_active_storms(timeout=timeout) or []):
            sid = str(s.get("id") or "").upper()
            if not sid or sid in seen:
                continue
            seen.add(sid)
            out.append({
                "id": sid, "name": (s.get("name") or "").upper(),
                "agency": warning_agency(sid[:2]) or "NHC",
                # Which feed this turned up in, kept apart from who warns on
                # it: a system in NHC's active list is being actively
                # advised, and one that is only in the NRL list is not.
                "feed": "NHC", "basin": sid[:2],
                "cls": s.get("classification") or "",
                "lat": _f(s.get("lat")), "lon": _f(s.get("lon")),
                "vmax": _f(s.get("vmax_kt"), 0), "mslp": _f(s.get("mslp_mb"), 0),
                "mdir": s.get("movement_dir"), "mkt": _f(s.get("movement_kt"), 0),
                "adv": str(s.get("advisory") or ""),
                # WHEN that position is for. The advisory runs on threes and
                # the b-deck is written on sixes, so the marker is routinely
                # a fix newer than the track under it and the fills beside
                # it -- a map that draws three different hours as one owes
                # the reader the hours.
                "fix_t": str(s.get("last_update") or ""),
                # Where NHC's own words live. Carried on the wire so a
                # right-click on the map can go straight to them instead of
                # re-asking CurrentStorms for a URL it already had.
                "adv_url": str(s.get("advisory_url") or ""),
                "disc_url": str(s.get("discussion_url") or ""),
                "invest": False,
            })
    except Exception as e:                                     # noqa: BLE001
        logger.warning("storm globe: NHC feed failed (%s: %s)",
                       type(e).__name__, e)
    try:
        import sat_tcweb
        for s in (sat_tcweb.active_storms() or []):
            m = re.match(r"^([a-z]{2})(\d{2})(\d{4})",
                         str(s.get("id") or "").lower())
            if not m:
                continue
            sid = "".join(m.groups()).upper()
            if sid in seen:
                continue
            seen.add(sid)
            num = int(m.group(2))
            # An invest's NRL id carries the hour it was opened
            # ("al9820262026091612"): what drop_unnamed_invests needs to
            # tell an invest too new for the last outlook from a dead one.
            bm = re.match(r"^[a-z]{2}\d{6}(\d{4})(\d{2})(\d{2})(\d{2})$",
                          str(s.get("id") or "").lower())
            born = ("%s-%s-%sT%s:00Z" % bm.groups()) if bm else ""
            out.append({
                "id": sid, "name": (s.get("name") or "").upper(),
                "agency": warning_agency(sid[:2]) or "JTWC",
                "feed": "NRL", "basin": sid[:2],
                "cls": s.get("type") or "",
                "lat": _f(s.get("lat")), "lon": _f(s.get("lon")),
                "vmax": _f(s.get("vmax"), 0), "mslp": None,
                "mdir": None, "mkt": None, "adv": "", "fix_t": "",
                "adv_url": "", "disc_url": "",
                "invest": num >= 90, "born": born,
            })
    except Exception as e:                                     # noqa: BLE001
        logger.warning("storm globe: NRL tcweb feed failed (%s: %s)",
                       type(e).__name__, e)
    for s in out:
        s["advised"] = is_advised(s)
        # post-tropical NOW (the advisory's class) -> the glyph draws hollow
        s["pt"] = (not s.get("invest")) and (s.get("cls") or "").upper() in POST_TROP_CLS
        s["st"] = (not s.get("invest")) and (s.get("cls") or "").upper() in SUBTROP_CLS
    if not advised_only:
        return out
    kept = [s for s in out if s["advised"]]
    for s in out:
        if not s["advised"]:
            logger.info("storm globe: %s %s is no longer advised "
                        "(feed=%s cls=%s) — not drawn as a system",
                        s.get("id"), s.get("name"), s.get("feed"),
                        s.get("cls"))
    return kept


# The letter JTWC writes an invest with, per ATCF basin, and NHC's.
_INVEST_LETTERS = {"WP": "W", "IO": "AB", "SH": "SP", "AL": "L", "EP": "E",
                   "CP": "C"}
# An invest opened within this long before an outlook may simply not be in
# it yet, however the outlook reads.
INVEST_OUTLOOK_SLACK_H = 1.0


def _iso_utc(v):
    try:
        return datetime.strptime(str(v)[:16], "%Y-%m-%dT%H:%M").replace(
            tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def drop_unnamed_invests(systems, gtwo=None, jtwc=None, timeout=20):
    """`systems` without the invests no agency is watching any more.

    NRL's catalog lists an invest until someone takes it down, and that can
    be days after the agency stopped writing about it: IO942026 (94A) was
    still there after JTWC's ABIO10 said "TROPICAL DISTURBANCE SUMMARY:
    NONE", so the auto-build kept giving it a tracker that spent minutes
    fetching and plotted nothing and a shear trend that failed every 45
    minutes, and the storm globe kept drawing it. is_advised passes every
    invest -- an invest is nobody's warning -- so this asks the outlooks
    instead: NHC's text outlook names its invests ("Central Subtropical
    Atlantic (AL98)"), and JTWC's bulletins list theirs.

    An invest is dropped only when the outlook that covers it came back,
    does not name it, and was issued after the invest was opened (NRL's id
    carries that hour). An outlook that did not come back, or one older than
    the invest, cannot say, and the invest stays.

    `gtwo` and `jtwc` are genesis_areas() and jtwc_areas() results; either
    is fetched here only when an invest needs it and it was not passed.
    """
    systems = list(systems or [])
    invests = [st for st in systems if st.get("invest")]
    if not invests:
        return systems
    nhc = [st for st in invests if st.get("basin") in ("AL", "EP", "CP")]
    if nhc and gtwo is None:
        gtwo = genesis_areas(timeout=timeout)
    if len(nhc) < len(invests) and jtwc is None:
        jtwc = jtwc_areas(timeout=timeout, alerts=False)
    texts = (gtwo or {}).get("text") or {}
    bulletins = (jtwc or {}).get("bulletins") or {}
    jtwc_named = {str(a.get("invest") or "").upper()
                  for a in (jtwc or {}).get("areas") or []}
    keep = []
    for st in systems:
        sid = str(st.get("id") or "").upper()
        basin, num = sid[:2], sid[2:4]
        if not st.get("invest") or basin not in _INVEST_LETTERS:
            keep.append(st)
            continue
        letters = _INVEST_LETTERS[basin]
        if basin in ("AL", "EP", "CP"):
            office = "NHC"
            tx = (texts.get("Atlantic") if basin == "AL" else
                  texts.get("Pacific") or texts.get("Central Pacific"))
            issued = _iso_utc((tx or {}).get("issued"))
            words = " ".join(a.get("title", "") + " " + a.get("body", "")
                             for a in ((tx or {}).get("areas") or {}).values())
            named = bool(re.search(r"\b(?:%s%s|%s%s)\b"
                                   % (basin, num, num, letters), words))
            heard = tx is not None
        else:
            office = "JTWC"
            which = ("ABIO10" if jtwc_outlook_url(basin, st.get("lon"))
                     == _ABIO_URL else "ABPW10")
            bl = bulletins.get(which)
            issued = _iso_utc((bl or {}).get("issued"))
            named = any(num + ch in jtwc_named for ch in letters)
            heard = bl is not None
        born = _iso_utc(st.get("born"))
        too_new = (born is not None and issued is not None
                   and born > issued - timedelta(hours=INVEST_OUTLOOK_SLACK_H))
        if heard and not named and not too_new:
            logger.info("storm globe: %s is no longer in %s's outlook -- "
                        "not drawn or built as a live invest", sid, office)
            continue
        keep.append(st)
    return keep


def live_systems(timeout=25):
    """active_systems() without the invests nobody is watching: the list to
    DRAW or BUILD from, for every caller that is not also fetching the
    outlooks itself.

    The storm globe's page always filtered. The Specialty hub's pickable dots
    and the surface analysis's storm symbols took active_systems() raw, so
    when NHC dropped AL98 for AL99 (18 Sep 2026) the page showed AL99 alone
    and the hub map beside it still offered AL98 -- NRL's catalog keeps an
    invest until someone takes it down. If the filter itself fails the raw
    list stands: a dead invest drawn is a smaller fault than a live storm
    missing."""
    systems = active_systems(timeout=timeout) or []
    try:
        return drop_unnamed_invests(systems, timeout=timeout)
    except Exception as e:                                     # noqa: BLE001
        logger.warning("storm globe: invest filter failed (%s: %s) -- "
                       "keeping the raw list", type(e).__name__, e)
        return systems


# ---------------------------------------------------------------------------
# ONE STORM'S GEOMETRY
# ---------------------------------------------------------------------------
# Sixteen points, because that is how a forecaster says it and how every
# advisory writes it -- "moving NNE at 17 kt", never "moving 026 at 17".
_COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")


def _motion(rows):
    """Present movement as {mdir, mkt, deg}, off the last two analyzed fixes.

    meso_globe's hover line has asked for st.mdir / st.mkt since it was
    written and nothing has ever supplied them, so every storm on the globe
    has been reporting its position and intensity and staying silent about
    the one thing a reader watches a track for.

    The decks carry no motion field -- ATCF publishes STORMDIR/STORMSPEED
    only on some techs and not reliably at tau 0 -- so it is derived the way
    a forecaster derives it: the bearing and rate between the two most
    recent BEST positions. Twelve hours apart at most; a wider gap is a deck
    with a hole in it, and two fixes a day apart average away the very thing
    the reader wants (which way it is going NOW), so that returns nothing
    rather than a number that looks current and is not.
    """
    best = {}
    for r in rows:
        if r.get("tau"):
            continue                       # tau 0 only -- same rule as the track
        if r["tech"] in ("BEST", "CARQ"):
            best.setdefault((r["cycle"], r["tech"]), r)
    fixes = [v for (c, t), v in sorted(best.items()) if t == "BEST"]
    if len(fixes) < 2:
        fixes = [v for (c, t), v in sorted(best.items())]
    if len(fixes) < 2:
        return None
    a, b = fixes[-2], fixes[-1]
    try:
        dt = (b["cycle"] - a["cycle"]).total_seconds() / 3600.0
    except Exception:                                          # noqa: BLE001
        return None
    if not 0 < dt <= 12.0:
        return None
    la0, lo0 = _f(a["lat"]), _f(a["lon"])
    la1, lo1 = _f(b["lat"]), _f(b["lon"])
    if None in (la0, lo0, la1, lo1):
        return None
    nm = _haversine_nm(la0, lo0, la1, lo1)
    p0, p1 = math.radians(la0), math.radians(la1)
    dlo = math.radians(lo1 - lo0)
    y = math.sin(dlo) * math.cos(p1)
    x = (math.cos(p0) * math.sin(p1)
         - math.sin(p0) * math.cos(p1) * math.cos(dlo))
    deg = (math.degrees(math.atan2(y, x)) + 360) % 360
    kt = nm / dt
    # A storm barely moving has no meaningful heading, so it reports none
    # and the readout says "stationary" — better than a bearing computed off
    # the jitter between two fixes in the same place.
    if kt < 1.0:
        return {"mdir": "", "mkt": round(kt, 1), "deg": None}
    return {"mdir": _COMPASS[int((deg + 11.25) % 360 / 22.5)],
            "mkt": round(kt, 1), "deg": round(deg)}


def _bdeck_track(rows):
    """Best-track history as [[lon, lat, vmax], ...], oldest first.

    A b-deck repeats every fix once per wind-radii threshold (34/50/64 kt),
    so the rows are collapsed on their cycle before anything is drawn --
    otherwise a mature hurricane's track is three coincident polylines and
    the casing under it goes three times as dark.
    """
    # BEST at tau 0, and CARQ only where a deck carries no BEST at all.
    # The first cut took either, first row wins -- which is fine on a real
    # b-deck (they are pure BEST at tau 0, checked on three live storms) and
    # wrong the moment anything else reaches this function: CARQ carries
    # tau -12 and -24 rows on the SAME cycle, so a negative-tau analysis
    # could become "the fix" and put the marker twelve hours behind the
    # storm. Requiring tau 0 makes that impossible either way.
    best, fallback = {}, {}
    for r in rows:
        if r.get("tau"):
            continue                       # tau 0 only; -12 is not a fix
        if r["tech"] == "BEST":
            best.setdefault(r["cycle"], r)
        elif r["tech"] == "CARQ":
            fallback.setdefault(r["cycle"], r)
    if not best:
        best = fallback
    if not best:
        return [], None
    newest = max(best)
    cut = newest.timestamp() - HISTORY_H * 3600.0
    keep = [best[c] for c in sorted(best) if c.timestamp() >= cut]
    # Paired explicitly rather than zipped against a separately built list:
    # _unwrap DROPS a point with a missing coordinate, and a shorter list
    # zipped back against the rows would silently pair every later fix with
    # the wrong intensity.
    keep = [r for r in keep if r["lon"] is not None and r["lat"] is not None]
    pts = _unwrap([(r["lon"], r["lat"]) for r in keep])
    return [[p[0], p[1], _f(r["vmax"], 0)] for p, r in zip(pts, keep)], \
        (keep[-1] if keep else None)


def _bdeck_is_another_storm(fix, sys_):
    """Why the deck's newest fix cannot be this system's, or "".

    See BDECK_MAX_LAG_H. DISTANCE is the witness: a deck nowhere near the
    feed's position is another storm. The clock, where the feed carries one,
    can only clear a deck -- one newer than the feed's fix, or within two
    days of it, is this storm moving on or its deck going quiet, however far
    that has taken it. Silent when the feed gives no position.
    """
    if fix is None:
        return ""
    la, lo = sys_.get("lat"), sys_.get("lon")
    fla, flo = _f(fix.get("lat")), _f(fix.get("lon"))
    if None in (la, lo, fla, flo):
        return ""
    nm = _haversine_nm(la, lo, fla, flo)
    if nm <= BDECK_MAX_LAG_NM:
        return ""
    ft = _iso_utc(sys_.get("fix_t"))
    if ft is not None:
        lag = (ft - fix["cycle"]).total_seconds() / 3600.0
        if lag <= BDECK_MAX_LAG_H:
            return ""
        return (f"its newest fix is {nm:.0f} nm and {lag:.0f} h from the "
                "feed's")
    return f"its newest fix is {nm:.0f} nm from the feed's"


def _wind_radii(rows, fix_cycle):
    """The 34/50/64 kt quadrant radii (nm, NE/SE/SW/NW) at the latest fix.

    This is the only public record of how big the storm's wind field
    actually is, and it is what turns a dot on a globe into a system with a
    footprint. ATCF pads unanalyzed radii with zero, and tc_discussion._col
    already collapses that to None, so a quadrant that was never analyzed
    stays absent instead of drawing a zero-radius arc.
    """
    out = {}
    for r in rows:
        if r["tech"] not in ("BEST", "CARQ") or r["cycle"] != fix_cycle:
            continue
        rad = r.get("rad")
        if rad not in (34, 50, 64):
            continue
        q = [_f(x, 0) for x in (r.get("quads") or [])]
        if len(q) == 4 and any(v for v in q):
            out[str(rad)] = q
    return out


def _forecast_track(adeck_rows):
    """(official forecast points, cycle) from the newest cycle that has one.

    NHC's basins carry OFCL in the interagency deck. Walks back through
    cycles because the newest cycle in an a-deck is routinely a model-only
    line posted before the official forecast lands.

    AN OFCI-ONLY CYCLE IS THAT CASE TOO, and it is skipped for the newest
    OFCL. OFCI is the PREVIOUS OFCL interpolated onto the new synoptic hour
    for the consensus aids (see tc_discussion.official_forecast): it posts an
    hour or two after 00/06/12/18Z and the OFCL for that hour only lands with
    the next full advisory, three hours later. Drawn in that gap it was a
    second, rougher copy of the forecast still in effect: it runs one
    interpolation step shorter, it carries no forecast wind radii past 72 h
    where OFCL runs them to 120, and NHC's cone is still the older OFCL's.
    Seen 2026-09-29 12-15Z. POLO's line stopped at 29.9N on the cone's left
    wall, 2 degrees short of the cone's tip, and NOLO's day-4 and day-5
    points had no rings. Both came back when OFCL landed, so every six hours
    they came and went. The older OFCL is the forecast the advisory in
    effect published, and _anchor_at_fix starts it from the newer fix.
    OFCI is kept only as a last resort, for a deck with no OFCL in reach.
    """
    import tc_discussion
    cycles = sorted({r["cycle"] for r in adeck_rows
                     if r["tech"] in ("OFCL", "OFCI")}, reverse=True)[:4]
    has_ofcl = {r["cycle"] for r in adeck_rows if r["tech"] == "OFCL"}
    for need_ofcl in (True, False):
        for cyc in cycles:
            if need_ofcl and cyc not in has_ofcl:
                continue
            pts = tc_discussion.official_forecast(adeck_rows, cyc)
            pts = [p for p in pts if p["tau_h"] <= FORECAST_H]
            if len(pts) >= 2:
                return pts, cyc
    return [], None


def _jtwc_forecast(sid, basin):
    """The JTWC official forecast, out of the warning prose.

    The a-decks for the JTWC basins carry no official tech at all -- the
    forecast exists only in the warning text (tc_discussion says so in
    parse_jtwc_forecast's own docstring, and the deck audit above confirmed
    it: WP202026's newest cycle held CARQ and nothing else). So the West
    Pacific, Indian Ocean and Southern Hemisphere get their forecast line
    from the same place the TC Discussion reads it.
    """
    import tc_discussion
    try:
        txt = tc_discussion.fetch_jtwc_warning(sid)
        if not txt:
            return [], None
        base, pts = tc_discussion.parse_jtwc_forecast(txt, basin)
        # The warning file stays on the server after the FINAL warning, so
        # "it fetched" is not "it is current" -- the base time decides.
        return ([p for p in pts if p["tau_h"] <= FORECAST_H],
                _dtg_age_h(base))
    except Exception as e:                                     # noqa: BLE001
        logger.info("storm globe: %s JTWC warning unavailable (%s)", sid, e)
        return [], None


def _guidance_cycle(adeck_rows):
    """The newest cycle with a real spread on it, or None.

    "Newest cycle" alone is not it: a deck's last cycle is often one aid's
    early row, and drawing that as the guidance would show a single line
    where forty exist six hours back. This takes the newest cycle carrying
    at least three distinct forecast aids.
    """
    by_cycle = {}
    for r in adeck_rows:
        k = _tech_kind(r["tech"])
        if k is None or r["tau"] <= 0:
            continue
        by_cycle.setdefault(r["cycle"], set()).add(r["tech"])
    for cyc in sorted(by_cycle, reverse=True):
        if len(by_cycle[cyc]) >= 3:
            return cyc
    return max(by_cycle) if by_cycle else None


def _members(adeck_rows, cycle):
    """The guidance spread at `cycle` as drawable polylines.

    One line per aid, taus ascending, deduped on tau because an a-deck
    repeats a model's row per wind threshold exactly as a b-deck does. Each
    line carries its class so the viewer can draw an ensemble member as a
    hairline, a consensus aid as a solid line, and a deterministic model as
    something you can actually pick out of the plume.
    """
    by_tech = {}
    for r in adeck_rows:
        if r["cycle"] != cycle:
            continue
        kind = _tech_kind(r["tech"])
        if kind is None or r["tau"] > FORECAST_H:
            continue
        by_tech.setdefault(r["tech"], {}).setdefault(r["tau"], r)
    out = []
    for tech, taus in sorted(by_tech.items()):
        rows = [taus[t] for t in sorted(taus)]
        if len(rows) < 2:
            continue
        out.append({"tech": tech, "kind": _tech_kind(tech),
                    "pts": _unwrap([(r["lon"], r["lat"]) for r in rows])})
    return out


# How finely the two SWEPT shapes below are drawn -- the approximate cone and
# the 34 kt envelope. Both are built by walking offsets along the forecast
# centerline, so their smoothness is entirely a property of how densely that
# centerline is resampled and how many segments close the caps.
#
# A JTWC warning gives four points across five days, and unioning circles at
# four points draws a cone with four bulges -- which reads as a claim about
# where the track bends rather than as the smooth envelope a cone is. The
# centerline is resampled to 2-hourly first. Cheap: the whole cone/envelope
# payload for five live systems is a few KB against a 21 MB page, so there
# is nothing to trade here against the isobars.
_SWEEP_STEP_H = 2.0        # centerline resample interval, hours


def _catmull(p0, p1, p2, p3, t):
    """One CENTRIPETAL Catmull-Rom sample between p1 and p2 at t in [0,1].

    Centripetal (the alpha=0.5 knot parameterization) and not the uniform
    variety on purpose: uniform Catmull-Rom cusps and loops where the
    control points are unevenly spaced, and a forecast track is exactly
    that -- 12-hourly to 72 h, then a 48-hour jump to 120. A cone with a
    loop in it would be worse than the corners this replaces. Centripetal
    is the variant with the no-cusp, no-self-intersection guarantee.
    """
    def knot(a, b, t0):
        d = math.hypot(b[0] - a[0], b[1] - a[1])
        return t0 + (d ** 0.5 or 1e-6)

    t0 = 0.0
    t1 = knot(p0, p1, t0)
    t2 = knot(p1, p2, t1)
    t3 = knot(p2, p3, t2)
    tt = t1 + (t2 - t1) * t

    def lerp(a, b, ta, tb, x):
        if tb - ta < 1e-12:
            return a
        f = (x - ta) / (tb - ta)
        return [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f]

    a1 = lerp(p0, p1, t0, t1, tt)
    a2 = lerp(p1, p2, t1, t2, tt)
    a3 = lerp(p2, p3, t2, t3, tt)
    b1 = lerp(a1, a2, t0, t2, tt)
    b2 = lerp(a2, a3, t1, t3, tt)
    return lerp(b1, b2, t1, t2, tt)


def _densify(fcst):
    """The forecast centerline resampled to _SWEEP_STEP_H, as (points, taus).

    Shared by the cone and the envelope because they were the same fifteen
    lines twice, and a resolution change that reached only one of them would
    draw a smooth envelope around a faceted cone.

    SPLINED, NOT JOINED. Resampling the piecewise-linear track only put more
    vertices on the straight bits: the heading is constant inside a segment
    and jumps at every forecast point, so the offset that builds the cone
    wall jumped with it and left a 30 degree corner at each bend no matter
    how finely the segments were cut. That corner is the artifact the
    densifying was supposed to remove in the first place.

    So the centerline is interpolated through the forecast points instead of
    between them. Defensible as meteorology, not just as geometry: the track
    between two 12-hourly points is unknown either way, and a cyclone
    recurves along a curve rather than turning a corner -- which is why the
    agencies smooth their own centerlines before sweeping a cone along them.
    The forecast POSITIONS are still hit exactly; only the path between them
    is a curve rather than a chord.
    """
    raw = _unwrap([(p["lon"], p["lat"]) for p in fcst])
    ftaus = [float(p["tau_h"]) for p in fcst]
    n = len(raw)
    if n < 3:                       # nothing to curve through
        ctrl = raw
    else:
        # End control points reflected through the endpoints, so the curve
        # leaves the first fix along the first leg instead of flattening.
        ctrl = ([[2 * raw[0][0] - raw[1][0], 2 * raw[0][1] - raw[1][1]]]
                + list(raw)
                + [[2 * raw[-1][0] - raw[-2][0], 2 * raw[-1][1] - raw[-2][1]]])
    pts, tau_at = [], []
    for i in range(n - 1):
        span = ftaus[i + 1] - ftaus[i]
        steps = max(1, int(round(span / _SWEEP_STEP_H)))
        for k in range(steps):
            f = k / float(steps)
            if n < 3:
                pts.append([raw[i][0] + (raw[i + 1][0] - raw[i][0]) * f,
                            raw[i][1] + (raw[i + 1][1] - raw[i][1]) * f])
            else:
                pts.append(_catmull(ctrl[i], ctrl[i + 1],
                                    ctrl[i + 2], ctrl[i + 3], f))
            tau_at.append(ftaus[i] + span * f)
    pts.append(list(raw[-1]))
    tau_at.append(ftaus[-1])
    return pts, tau_at


_SWEEP_THETA = 72          # directions sampled around each swept shape

# 34 kt DANGER SWATH sizing -- PORTED FROM THE DRAWN PRODUCT, deliberately and
# to the number. tropical_atl/_epac/_wpac already draw this layer on the cone
# forecast PNG ("34-kt Wind Danger Area (FrostByte swath)", the cyan dashed
# outline), and the globe was computing its own weaker version of the same
# claim. Evan: "it is correct here. just copy what this does."
#
# At each forecast point the swath radius is
#     the 34 kt reach on that bearing (the same quadrant radii the yellow
#       wedges are drawn from, blended smoothly around the compass)
#   + _SWATH_BASE_NM, a fixed standoff so it always clears the wedge
#   + _SWATH_ERROR_SCALE x the position uncertainty at that lead time.
#
# The 1.65 is what makes it a SHIP-AVOIDANCE layer rather than a restatement
# of the cone: the centre can be anywhere in the cone, so the wind reaches its
# own radius past the cone's edge, and the swath is padded well beyond the
# mean-error cone rather than to it. It is also what was missing here, and why
# the globe's envelope could sit ON the cone edge -- which is the thing that
# cannot happen physically, since a storm riding the left edge of its cone
# still blows 34 kt for a hundred miles to the left of that.
_SWATH_BASE_NM = 15.0
_SWATH_ERROR_SCALE = 1.65

# The position-uncertainty table the SWATH uses, which is NOT _CONE_NM. Two
# tables for what sounds like one quantity, because they answer different
# questions and the products already keep them apart: _CONE_NM is what this
# module draws an approximate CONE from, and this is what the drawn products
# pad their danger area by. They had drifted several nm apart by lead time,
# which on a copied layer is exactly the silent divergence this suite keeps
# catching -- so these are the products' own numbers, basin for basin, and
# test_the_swath_table_matches_the_drawn_products reads them straight back
# out of those modules and fails if either side moves.
#
#   AL          <- tropical_atl.TRACK_ERROR_NM
#   EP, CP      <- tropical_epac.TRACK_ERROR_NM
#   WP, IO, SH  <- tropical_wpac.TRACK_ERROR_NM
_SWATH_ERR_NM = {
    "AL": {0: 0, 12: 25, 24: 39, 36: 49, 48: 62, 60: 77, 72: 95, 96: 134,
           120: 200, 144: 266, 168: 332},
    "EP": {0: 0, 12: 25, 24: 37, 36: 48, 48: 56, 60: 66, 72: 78, 96: 106,
           120: 138, 144: 170, 168: 202},
    "WP": {0: 0, 12: 30, 24: 55, 36: 75, 48: 95, 72: 140, 96: 180, 120: 220,
           144: 260, 168: 300},
}
_SWATH_ERR_NM["CP"] = _SWATH_ERR_NM["EP"]
_SWATH_ERR_NM["IO"] = _SWATH_ERR_NM["SH"] = _SWATH_ERR_NM["WP"]


def _sweep(pts, tau_at, radius_fn, simplify_deg=0.008):
    """The region swept along a centerline, as one simple closed ring.

    THE CONSTRUCTION, and why it is a union rather than a walk. A cone is
    defined as the ENVELOPE OF THE CIRCLES -- NHC's words -- and the 34 kt
    envelope is the same thing with a direction-dependent radius. Both were
    built by walking the left-hand offsets out and the right-hand offsets
    back, which draws that envelope correctly only while the track is
    straighter than the offset is wide. It is not, often: a 130 kt hurricane
    carries 150 nm of 34 kt wind and can turn through 60 degrees in twelve
    hours, and a forecast anchored at a newer fix can flare 25 nm of cone
    across almost no distance at all. The walls then lap each other, the
    ring comes back with a bowtie in it, and repairing that after the fact
    cuts a straight chord across the shape -- which is what put a chord
    through KARINA's and MARIE's cones with the envelope sitting INSIDE the
    cone it is supposed to contain.

    So the shapes are not walked any more. Each centerline point contributes
    the closed shape of its own reach, and the union of those IS the swept
    region -- by definition, with no walls to cross, no caps to orient, and
    no repair to lose area to. The ends round themselves because the first
    and last shapes are in the union like every other.

    `radius_fn(i, tau, bearing_deg)` returns nautical miles; `i` is the
    centerline index, for a radius that depends on WHERE as well as when. `simplify_deg` is
    how finely the outline is described -- 0.008 deg is half a nautical
    mile, which keeps the shape honest right at the storm where a cone's
    radius is still small, and costs a couple of hundred vertices for a
    five-day shape. Returns [] when shapely is missing or the union
    degenerates; every caller already treats an empty ring as "this storm
    has no such layer".
    """
    try:
        from shapely.geometry import Polygon
        from shapely.ops import unary_union
    except Exception:                                         # noqa: BLE001
        return []
    outlines = []
    for i, ((lon, lat), tau) in enumerate(zip(pts, tau_at)):
        clat = max(0.15, math.cos(math.radians(lat)))
        ring = []
        for k in range(_SWEEP_THETA):
            b = 360.0 * k / _SWEEP_THETA
            rd = max(0.0, float(radius_fn(i, tau, b))) / 60.0
            if rd <= 0:
                continue
            br = math.radians(b)
            ring.append((lon + math.sin(br) * rd / clat,
                         lat + math.cos(br) * rd))
        if len(ring) >= 3:
            outlines.append(ring)
    # CAPSULES between consecutive outlines, not the outlines alone: the
    # convex hull of a neighbouring pair fills the gap between them exactly,
    # which is what lets the sweep be honest at any centerline spacing
    # instead of scalloping wherever the shapes stop overlapping. Straight
    # off the drawn product's own _envelope_polys.
    shapes = []
    try:
        from shapely.geometry import MultiPoint
        for a, b in zip(outlines, outlines[1:]):
            shapes.append(MultiPoint(list(a) + list(b)).convex_hull)
        if len(outlines) == 1:
            shapes.append(Polygon(outlines[0]))
    except Exception:                                         # noqa: BLE001
        shapes = []
    shapes = [g for g in shapes if not g.is_empty and g.geom_type == "Polygon"]
    if not shapes:
        return []
    try:
        u = unary_union(shapes)
        # A union of overlapping discs along a continuous track is connected;
        # a stray piece means one shape had zero reach and fell out of the
        # chain, so the main body is the answer either way.
        best = max(getattr(u, "geoms", [u]), key=lambda g: g.area)
        if simplify_deg:
            best = best.simplify(simplify_deg, preserve_topology=True)
        out = [[round(float(x), 2), round(float(y), 2)]
               for x, y in best.exterior.coords]
    except Exception:                                         # noqa: BLE001
        return []
    if len(out) > 1 and out[0] == out[-1]:
        out = out[:-1]
    return out if len(out) >= 3 else []


def _swept_cone(fcst, basin):
    """A cone swept from nominal track-error circles along `fcst`.

    The cone IS a swept circle -- the envelope of the 2/3-probability
    circles at each forecast time -- so this builds it that way rather than
    approximating the shape some other way: a circle at every point of the
    densified centerline, unioned (see _sweep for why a union and not a
    walk).

    Used ONLY where no official polygon exists (the JTWC basins). The radii
    are nominal, the payload says so, and the viewer draws it dashed and
    labeled "approx." so it can never be mistaken for NHC's own product.
    """
    table = _CONE_NM.get(basin)
    if not table or len(fcst) < 2:
        return []
    taus = sorted(table)

    def radius(tau):
        if tau <= taus[0]:
            return table[taus[0]] * (tau / max(taus[0], 1e-6))
        for a, b in zip(taus, taus[1:]):
            if a <= tau <= b:
                f = (tau - a) / (b - a)
                return table[a] + (table[b] - table[a]) * f
        return table[taus[-1]]

    # DENSIFY the centerline first. A JTWC warning gives four forecast
    # points across five days; unioning circles at four points draws a cone
    # with four bulges, which reads as a claim about where the track bends
    # rather than as the smooth envelope the cone actually is. _densify
    # splines through the fixes, so the circles sit where the track really
    # goes rather than on the chords between its corners.
    pts, tau_at = _densify(fcst)
    return _sweep(pts, tau_at, lambda _i, tau, _b: radius(tau))


def _iso_utc(txt):
    """An aware UTC datetime out of NHC's `lastUpdate`, or None.

    The feed writes "2026-09-08T09:00:00.000Z", which is not a form
    fromisoformat took before 3.11 -- and the whole point of the stamp is to
    be COMPARED with a deck cycle, so a silent parse failure would quietly
    hand every argument back to the feed.
    """
    t = (txt or "").strip()
    if not t:
        return None
    t = t.replace("Z", "+00:00")
    try:
        d = datetime.fromisoformat(t)
    except ValueError:
        try:
            d = datetime.strptime(t[:19], "%Y-%m-%dT%H:%M:%S")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _hours_since(when):
    """Hours between `when` (aware UTC) and now, or None."""
    if when is None:
        return None
    try:
        return (datetime.now(timezone.utc) - when).total_seconds() / 3600.0
    except Exception:                                          # noqa: BLE001
        return None


def _dtg_age_h(dtg):
    """Hours since a JTWC 'DDHHMM' warning base time, or None.

    Same month-rollover care tc_discussion._product_age_h takes: the day of
    month is all the stamp carries, so a stamp from last month must not read
    as one from next week.
    """
    if not dtg or len(str(dtg)) != 6:
        return None
    try:
        dd, hh, mm = (int(str(dtg)[i:i + 2]) for i in (0, 2, 4))
    except ValueError:
        return None
    now = datetime.now(timezone.utc)
    try:
        t = now.replace(day=dd, hour=hh, minute=mm, second=0, microsecond=0)
    except ValueError:
        return None
    if t > now + timedelta(hours=6):
        t -= timedelta(days=28)
    return max(0.0, (now - t).total_seconds() / 3600.0)


def _track_at(fcst, tau):
    """(lat, lon) on the forecast line at `tau` hours, linear between taus
    and held at either end. Longitude is taken across the short way, so a
    dateline crosser is not interpolated round the world."""
    pts = sorted(fcst, key=lambda p: p["tau_h"])
    if tau <= pts[0]["tau_h"]:
        return pts[0]["lat"], pts[0]["lon"]
    for a, b in zip(pts, pts[1:]):
        if tau <= b["tau_h"]:
            f = (tau - a["tau_h"]) / float(b["tau_h"] - a["tau_h"])
            dlon = b["lon"] - a["lon"]
            dlon -= 360.0 * round(dlon / 360.0)
            return (a["lat"] + f * (b["lat"] - a["lat"]),
                    a["lon"] + f * dlon)
    return pts[-1]["lat"], pts[-1]["lon"]


def _forecast_is_current(fcst, age_h, lat, lon, lead_h=0.0):
    """(ok, why) for an official forecast that is about to be drawn.

    Two independent tests, because they fail in different ways. The CLOCK
    catches a storm the agency stopped advising -- its last forecast stays
    on the server forever and nothing in the file says it is final. The
    ANCHOR catches everything else: a forecast whose hour-0 position is not
    where the storm is cannot be describing this storm's future, whatever
    its header claims.

    `lead_h` is how many hours the fix is NEWER than the forecast's hour 0,
    and the anchor is measured where the forecast put the storm at that
    hour. Between a synoptic hour and its OFCL the track drawn is the older
    cycle's (see _forecast_track) and the fix is the intermediate
    advisory's, six hours on. Against hour 0 itself a storm moving over 30
    kt was already past the 180 nm bar, and would have lost its line for
    the length of every gap.
    """
    if not fcst:
        return False, ""
    if age_h is not None and age_h > FORECAST_MAX_AGE_H:
        return False, f"last forecast {age_h:.0f} h ago"
    if lat is None or lon is None:
        return True, ""
    p0 = min(fcst, key=lambda p: p["tau_h"])
    if p0["tau_h"] > 6:
        return True, ""            # no hour-0 row to anchor against
    alat, alon = _track_at(fcst, max(0.0, lead_h or 0.0))
    d = _haversine_nm(lat, lon, alat, alon)
    if d > FORECAST_ANCHOR_NM:
        return False, f"forecast starts {d:.0f} nm from the current fix"
    return True, ""


def _members_anchored(members, lat, lon):
    """(ok, why) for a guidance plume about to be drawn.

    Measured on the members' own starting points rather than on the cycle
    stamp: a deck can post a fresh cycle whose aids all begin at the last
    analyzed position, and that is exactly as detached as an old cycle.
    """
    if lat is None or lon is None or not members:
        return True, ""
    d = [_haversine_nm(lat, lon, m["pts"][0][1], m["pts"][0][0])
         for m in members if m.get("pts")]
    if not d:
        return True, ""
    d.sort()
    med = d[len(d) // 2]
    if med > FORECAST_ANCHOR_NM:
        return False, f"guidance starts {med:.0f} nm from the current fix"
    return True, ""


def _haversine_nm(lat1, lon1, lat2, lon2):
    """Great-circle distance in nautical miles."""
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2))
         * math.sin(dlon / 2) ** 2)
    return 2 * math.asin(min(1.0, math.sqrt(a))) * 3440.065


def _ofcl_radii(adeck_rows, cycle, rad=34):
    """The official forecast's own quadrant radii per tau, in nm.

    NHC forecasts the wind field, not just the track: every OFCL row at a
    tau carries NE/SE/SW/NW radii for 34, 50 and 64 kt. That is what makes a
    real wind envelope possible rather than a guess bolted onto the cone.
    A quadrant ATCF never analyzed comes back None from tc_discussion._col
    and is read as "no 34 kt wind that way" -- zero reach, not zero radius.
    """
    out = {}
    # Same OFCL-over-OFCI rule the track uses (tc_discussion.official_forecast):
    # the interpolated aid is a six-hour-old wind field, and which one landed here
    # was previously decided by a dict overwrite in a-deck file order.
    _techs = ("OFCL",) if any(r["tech"] == "OFCL" and r["cycle"] == cycle
                              for r in adeck_rows) else ("OFCL", "OFCI")
    for r in adeck_rows:
        if r["tech"] not in _techs or r["cycle"] != cycle:
            continue
        if r.get("rad") != rad:
            continue
        raw = (r.get("quads") or [])
        if len(raw) != 4:
            continue
        # ALL FOUR ABSENT is not a wind field of zero -- it is NHC not
        # forecasting the wind field that far. They publish radii to 72 h
        # and the track to 120, so reading the empty rows as "no 34 kt
        # wind" collapsed the envelope onto the cone across the last two
        # days, exactly where the storm was forecast strongest. Those rows
        # are dropped, and _quad_at's clamp then holds the last forecast
        # size forward.
        #
        # A row with SOME quadrants missing is different and stays: at
        # EP112026's tau 60 the northeast really had gone to nothing while
        # the other three still ran 85-124 nm. Zero is right there.
        if not any(x for x in raw):
            continue
        out[int(r["tau"])] = [(_f(x, 0) or 0.0) for x in raw]
    return out


def _quad_at(radii, tau, bearing_deg):
    """The wind reach in nm at `bearing_deg` and `tau`, interpolated.

    Quadrants are ATCF's: NE spans 0-90 clockwise from north, then SE, SW,
    NW. Interpolated ACROSS the quadrant boundary as well as across tau, so
    an asymmetric field (60 nm northeast, 180 southeast, is a real forecast)
    turns into a smooth envelope instead of four steps.
    """
    if not radii:
        return 0.0
    taus = sorted(radii)
    if tau <= taus[0]:
        q = radii[taus[0]]
    elif tau >= taus[-1]:
        q = radii[taus[-1]]
    else:
        a = max(t for t in taus if t <= tau)
        b = min(t for t in taus if t >= tau)
        f = 0.0 if b == a else (tau - a) / float(b - a)
        q = [radii[a][i] + (radii[b][i] - radii[a][i]) * f for i in range(4)]
    # the four values sit at the quadrant CENTRES (45, 135, 225, 315)
    ang = (bearing_deg % 360.0 - 45.0) / 90.0
    i0 = int(math.floor(ang)) % 4
    fr = ang - math.floor(ang)
    return q[i0] * (1.0 - fr) + q[(i0 + 1) % 4] * fr


def _drop_overtaken(fcst, moved):
    """Forecast points the anchored hour 0 has already gone past.

    THE BASKETBALL COURT. Anchoring the envelope at the latest fix (see the
    caller) replaces the OFCL hour-0 POSITION and leaves the rest of the
    forecast alone -- but that fix is newer in time than hour 0, and a
    quick-moving storm can already be past its own hour-3 point. When it is,
    the centerline's first leg runs BACKWARDS, and every bearing taken off
    it is reversed: the walls swap sides and the rear cap is drawn across
    the front. The ring then crosses itself, and the two chords that close
    the crossing are the straight edges that made a 34 kt envelope look like
    a basketball court on the map. Seen live on KARINA (EP112026), whose
    advisory fix sat 54 nm along-track of its own OFCL hour 0.

    So a point the anchor has overtaken is dropped: it is a forecast for a
    time that has already happened, and keeping it puts the envelope's first
    leg in the past. `moved` is the ORIGINAL hour-0 position, which is what
    gives the direction of travel -- the anchored track cannot supply it,
    since the leg in question is the broken one.

    Never returns fewer than two points: an envelope needs a line, and if
    dropping would leave a single fix the caller is better off with the
    un-anchored forecast than with none.
    """
    if len(fcst) < 3 or not moved:
        return fcst
    a = fcst[0]
    clat = max(0.15, math.cos(math.radians(a["lat"])))
    ux = (fcst[1]["lon"] - moved["lon"]) * clat
    uy = fcst[1]["lat"] - moved["lat"]
    n = math.hypot(ux, uy)
    if n < 1e-9:
        return fcst
    ux, uy = ux / n, uy / n
    # Only the LEADING run of overtaken points comes off. The first cut
    # tested every tau against the first leg's heading, so a forecast that
    # recurves -- POLO (EP172026) looping east then back northwest, ODALYS
    # stalling and turning east -- lost its day-4 and day-5 points for
    # lying "behind" a direction the storm had long since left, and NHC's
    # own cone ran two days past the end of the line drawn inside it.
    rest = list(fcst[1:])
    while len(rest) > 1:
        q = rest[0]
        ahead = ((q["lon"] - a["lon"]) * clat * ux
                 + (q["lat"] - a["lat"]) * uy)
        if ahead > 0:
            break
        rest.pop(0)
    return [a] + rest


# How far the marker may sit from the deck before the two are treated as
# different claims about where the storm is. Under this they are the same
# fix, differently rounded -- both feeds report to a tenth of a degree --
# and nothing is moved.
#
# SMALL ON PURPOSE. The envelope's own anchor used 25 nm, which is a
# sensible "don't bother" for a shape 300 nm across and far too coarse for
# a marker: EP132026 MARIE, ambling at 8 kt, put its 09Z advisory 24 nm
# from its 06Z hour 0 -- a real three-hourly step, under the old bar, and
# still a visible gap between the glyph and the dot at any zoom worth
# having. There is no cost to moving hour 0 a few miles when it is already
# nearly right, and a rule with no exceptions is one the reader can trust:
# the initial spot IS the marker.
FIX_SAME_NM = 5.0

# ...and how far NHC's cone may sit behind that fix before the map says so.
# Wider than FIX_SAME_NM because these are different questions: a few miles
# decides whether to MOVE a point, and this decides whether a reader can SEE
# that the cone's apex is not under the glyph. Inside 20 nm it is behind the
# marker's own footprint at any zoom the globe offers.
#
# Some lag here is normal and is not a defect: NHC publishes a cone with an
# advisory, the best track is fixed on the synoptic sixes, and between the
# two a storm that is being analyzed but not re-advised has moved. The map
# plots the newest fix and says how far back the cone it is drawing was
# drawn from -- what it must never do is show the two as one claim.
CONE_LAG_NM = 20.0


def _anchor_at_fix(fcst, lat, lon, vmax=None):
    """The forecast, starting where the storm actually IS.

    ONE INITIAL SPOT. An OFCL hour 0 is the CYCLE's analysis and the marker
    is the latest advisory's, and on a three-hourly intermediate they are
    different positions: EP122026 LOWELL, running 18 kt, had its 09Z fix 50
    nm up-track of its own 06Z hour 0. Drawn as they came, the map had two
    initial positions -- an unlabeled dot with the hour-0 wind field around
    it, and then the glyph carrying the name and the intensity a step
    further along, which is exactly how it reads: as though the storm had
    been labeled on the second point of its own forecast.

    Hour 0 is not a forecast. It is a fix, and the newer fix is the better
    one, so it is the one the line starts from -- and the points that fix
    has already gone past come off (see _drop_overtaken). Every later tau is
    NHC's and is not touched.

    Returns a new list; the caller's is left alone.
    """
    if not fcst or lat is None or lon is None:
        return fcst
    out = [dict(p) for p in fcst]
    if out[0].get("tau_h", 0) > 6:
        return out                      # no hour-0 row to anchor anything on
    if _haversine_nm(lat, lon, out[0]["lat"], out[0]["lon"]) <= FIX_SAME_NM:
        return out
    was = dict(out[0])
    out[0]["lat"], out[0]["lon"] = lat, lon
    if vmax is not None:
        # The dot is the current position now, so it carries the current
        # intensity -- which is what colours it.
        out[0]["vmax_kt"] = vmax
    return _drop_overtaken(out, was)


def _join_fix(hist, lat, lon, vmax):
    """Run the best track up to the latest fix.

    Same split as _anchor_at_fix, from the other side: a b-deck is posted on
    the synoptic sixes and the advisory position can be three hours newer,
    so the drawn history stopped short of the glyph and left it hanging off
    the end of its own track. The advisory position is an analyzed fix too
    -- it is simply not in the deck yet -- and it belongs on the end of the
    line it continues.

    Guarded on DIRECTION, not on trust: a feed position behind the deck's
    last fix is a stale one, and appending it would draw the last leg
    backwards. Longitude is unwrapped onto the track's own frame first, or a
    dateline crosser gets a segment right around the world.
    """
    if lat is None or lon is None or not hist:
        return hist
    lx, ly = hist[-1][0], hist[-1][1]
    while lon - lx > 180.0:
        lon -= 360.0
    while lon - lx < -180.0:
        lon += 360.0
    if _haversine_nm(ly, lx, lat, lon) <= FIX_SAME_NM:
        return hist
    if len(hist) >= 2:
        clat = max(0.15, math.cos(math.radians(ly)))
        ux, uy = (lx - hist[-2][0]) * clat, ly - hist[-2][1]
        if (lon - lx) * clat * ux + (lat - ly) * uy <= 0:
            return hist
    return list(hist) + [[_f(lon), _f(lat), _f(vmax, 0)]]


def _cone_local_nm(cone, lon, lat):
    """How wide the DRAWN cone is at this point, in nm: the distance to its
    nearest boundary vertex.

    The drawn product calibrates its swath to the official cone polygon
    exactly this way (tropical_atl, "Danger swath calibrated to KMZ cone"),
    and for the same reason: a nominal error table is what you use when the
    agency has not published a cone, and their actual one is what you use
    when they have. Returns 0.0 with no polygon, which leaves the table.

    The longitude gap is taken THE SHORT WAY. CPHC's cone package writes
    east of the dateline as 0-360 (NOLO, 2026-09-29: cone 179.5..196.3,
    track -164..-178), so the raw difference put every vertex 360 degrees
    away -- 21,600 nm of "cone width", a 34 kt envelope with latitudes of
    +-500, and the viewer drew those as dashed chords across the whole
    Pacific.
    """
    if not cone:
        return 0.0
    clat = max(0.2, math.cos(math.radians(lat)))
    best = None
    for x, y in cone:
        dx = (x - lon + 180.0) % 360.0 - 180.0
        d = math.hypot(dx * clat, y - lat)
        if best is None or d < best:
            best = d
    return 0.0 if best is None else best * 60.0


def _wind_envelope(fcst, basin, radii, cone=None):
    """Where 34 kt winds could reach once track uncertainty is allowed for.

    THE CLAIM, stated plainly because it is FrostByte's and not NHC's: the
    cone says where the CENTRE may go; the wind field extends past the
    centre by the forecast radii. Adding them -- the uncertainty circle
    swollen, direction by direction, by the 34 kt reach on that side -- is
    where tropical-storm-force winds could occur if the track verifies
    anywhere inside its own cone.

    That is the same quantity NHC's wind-speed-probability products answer
    with a full Monte Carlo over track, intensity and size. This is the
    deterministic outline of it, so the viewer draws it dashed and the
    readout names it as ours.

    Same union as the cone (_sweep), with the radius depending on direction
    as well as tau. That is what makes the rear of the wind field come out
    right without a cap to orient: the shape at the current position is a
    closed one with the storm's own 34 kt reach in every direction, so
    everything the field reaches BEHIND the centre is in the union already.

    PORTED FROM THE DRAWN PRODUCT, to the number. The cone-forecast PNG has
    carried this layer all along -- "34-kt Wind Danger Area (FrostByte
    swath)", the cyan dashed outline -- and the globe was computing a weaker
    version of the same claim beside it. See _SWATH_BASE_NM for the sizing
    and why the 1.65 on the position-uncertainty term is the part that
    matters: without it the envelope only CONTAINED the cone rather than
    standing off it, and wherever the drawn cone was wider than this
    module's nominal table the two collapsed onto each other. 26 of 226
    points around MARIE's cone had under 10 nm of clearance, some had none,
    and a storm riding the left edge of its cone with no 34 kt winds to the
    left of it is not a thing that happens.

    The position-uncertainty term is the LARGER of the nominal table and the
    drawn cone's own local radius, so the swath tracks whichever cone is
    actually on the map (_cone_local_nm).
    """
    table = _SWATH_ERR_NM.get(basin) or _CONE_NM.get(basin)
    if not table or len(fcst) < 2 or not radii:
        return []
    taus = sorted(table)

    def track_err(tau):
        if tau <= taus[0]:
            return table[taus[0]] * (tau / max(taus[0], 1e-6))
        for a, b in zip(taus, taus[1:]):
            if a <= tau <= b:
                f = (tau - a) / (b - a)
                return table[a] + (table[b] - table[a]) * f
        return table[taus[-1]]

    pts, tau_at = _densify(fcst)
    # The drawn cone's local half-width at each centerline point, once.
    local = [_cone_local_nm(cone, lon, lat) for lon, lat in pts]
    idx = {id(t): i for i, t in enumerate(tau_at)}

    def reach(i, tau, bearing):
        """The swath radius at centerline point `i`, that hour, that way."""
        return (_quad_at(radii, tau, bearing)
                + _SWATH_BASE_NM
                + _SWATH_ERROR_SCALE * max(track_err(tau), local[i]))

    return _sweep(pts, tau_at, reach)


def _adv_slug(adv):
    """NHC's own advisory token as it appears in a filename: 049A.

    THE LETTER IS THE WHOLE POINT. An INTERMEDIATE advisory publishes its
    own GIS package -- ep122026_5day_049A.zip, cone redrawn from the
    position it has just fixed -- and this used to strip every non-digit
    out of the number before building the URL. "049a" became "049", which
    is a real file and answers 200: the 0900Z cone, fetched for a map whose
    marker, best track and forecast were all on the 1200Z fix. Evan, seeing
    it: "now the cone lags behind the initial point". It was three hours
    behind, and the letter is what says so.
    """
    m = re.match(r"^0*(\d+)\s*([A-Za-z]?)$", str(adv or "").strip())
    return m.group(1).zfill(3) + m.group(2).upper() if m else ""


def _nhc_cone(sid, adv=""):
    """NHC's OWN cone polygon for this storm, as (points, origin).

    The [storm]_5day_latest.zip is the same GIS package tropical_atl reads
    for coastal watch/warning breakpoints; the `pgn` layer in it is the cone
    of uncertainty exactly as NHC drew it, so where this answers there is no
    reason to sweep our own.

    `origin` is the package's OWN hour-0 position, off the `pts` layer in
    the same zip -- the advisory position the cone was drawn from. It rides
    back so the caller can check the cone against the fix the rest of the
    map is using rather than assume they agree, which is the assumption
    that let a stale cone through unremarked.
    """
    import requests
    try:
        import shapefile                                   # pyshp
    except Exception:                                          # noqa: BLE001
        return [], None
    urls = []
    slug = _adv_slug(adv)
    if slug:
        urls.append("https://www.nhc.noaa.gov/gis/forecast/archive/"
                    f"{sid.lower()}_5day_{slug}.zip")
    urls.append("https://www.nhc.noaa.gov/gis/forecast/archive/"
                f"{sid.lower()}_5day_latest.zip")
    for url in urls:
        try:
            r = requests.get(url, headers=_HDRS, timeout=25)
            if r.status_code != 200 or len(r.content) < 500:
                continue
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                names = zf.namelist()
                base = None
                for n in names:
                    low = n.lower()
                    if low.endswith(".shp") and "pgn" in low:
                        base = n[:-4]
                        break
                if base is None:
                    continue
                sf = shapefile.Reader(
                    shp=io.BytesIO(zf.read(base + ".shp")),
                    dbf=io.BytesIO(zf.read(base + ".dbf")),
                    shx=io.BytesIO(zf.read(base + ".shx")))
                shapes = sf.shapes()
                if not shapes:
                    continue
                # The cone is one polygon; take the largest part so a
                # multipart record cannot ship a stray islet as the cone.
                best, best_n = None, -1
                for sh in shapes:
                    parts = list(sh.parts) + [len(sh.points)]
                    for a, b in zip(parts, parts[1:]):
                        if b - a > best_n:
                            best_n, best = b - a, sh.points[a:b]
                if best:
                    return ([[round(float(x), 2), round(float(y), 2)]
                             for x, y in best], _cone_origin(zf, names))
        except Exception as e:                                 # noqa: BLE001
            logger.info("storm globe: cone %s from %s failed (%s)",
                        sid, url.rsplit("/", 1)[-1], e)
    return [], None


def _cone_origin(zf, names):
    """The advisory position the cone in this package was drawn from.

    The `pts` layer is the forecast track NHC shipped with the cone, and
    its first point is hour 0. Guarded to None: a package without the
    layer still ships its cone, unchecked, which is exactly where this
    started.
    """
    try:
        import shapefile                                   # pyshp
        for n in names:
            low = n.lower()
            if not (low.endswith(".shp") and "pts" in low):
                continue
            b = n[:-4]
            sf = shapefile.Reader(shp=io.BytesIO(zf.read(b + ".shp")),
                                  dbf=io.BytesIO(zf.read(b + ".dbf")),
                                  shx=io.BytesIO(zf.read(b + ".shx")))
            shapes = sf.shapes()
            if shapes and shapes[0].points:
                x, y = shapes[0].points[0]
                return [_f(x), _f(y)]
    except Exception as e:                                     # noqa: BLE001
        logger.info("storm globe: cone package has no hour 0 (%s)", e)
    return None


# Saffir-Simpson, plus the two sub-hurricane classes the advisories use.
# Ordered strongest first so the first threshold met is the answer.
_CATS = ((137, "Cat 5"), (113, "Cat 4"), (96, "Cat 3"), (83, "Cat 2"),
         (64, "Cat 1"), (34, "Trop Storm"), (0, "Trop Dep"))


def _cat_name(kt):
    if kt is None:
        return ""
    for lo, name in _CATS:
        if kt >= lo:
            return name
    return ""


def track_table(sid, adeck_text=None):
    """The official forecast as ROWS: tau, valid time, position, intensity,
    class and the forecast wind field at each point.

    The map answers "where is it going" at a glance and cannot be read off:
    nobody gets 18.7N 161.8W and 95 kt out of a glyph on a sphere. This is
    the same forecast as a table you can read a number out of, copy, or hand
    to somebody who wants the numbers rather than the picture.

    Returns [] when the deck carries no official forecast -- the JTWC basins
    publish theirs in the warning prose, not the deck, and a table is not the
    place to start parsing that.
    """
    import tc_discussion
    txt = adeck_text if adeck_text is not None else tc_discussion.fetch_adeck(sid)
    if not txt:
        return []
    rows = tc_discussion.parse_atcf(txt)
    pts, cyc = _forecast_track(rows)
    if not pts or cyc is None:
        return []
    radii = {str(rad): _ofcl_radii(rows, cyc, rad) for rad in (34, 50, 64)}
    out = []
    for p in pts:
        tau = int(p["tau_h"])
        vmax = _f(p["vmax_kt"], 0)
        row = {"tau": tau,
               "valid": (cyc + timedelta(hours=tau)
                         if isinstance(cyc, datetime) else None),
               "lat": _f(p["lat"]), "lon": _f(p["lon"]),
               # OFCL carries no forecast pressure -- official_forecast
               # returns position and intensity only -- so there is no
               # pressure column to leave empty.
               "vmax": vmax, "cat": _cat_name(vmax), "radii": {}}
        for key in ("34", "50", "64"):
            q = (radii.get(key) or {}).get(tau)
            if q and any(q):
                row["radii"][key] = [(x or 0.0) for x in q]
        out.append(row)
    return out


def storm_layers(sys_):
    """Everything drawable for ONE system, merged into its dict.

    Every fetch is guarded independently: a storm whose a-deck has not been
    posted yet still gets its history and its marker, and one whose decks
    are entirely missing (a fresh invest, usually) still gets the position
    the feed gave it. A picker that drops a storm because a track file was
    late is worse than one that shows the storm with less on it.
    """
    import tc_discussion
    sid = sys_["id"]
    sys_.setdefault("hist", [])
    sys_.setdefault("fcst", [])
    sys_.setdefault("cone", [])
    sys_.setdefault("cone_src", "")
    sys_.setdefault("members", [])
    sys_.setdefault("radii", {})
    sys_.setdefault("r34", [])
    sys_.setdefault("r34_src", "")
    try:
        btxt = tc_discussion.fetch_bdeck(sid)
        if btxt:
            brows = tc_discussion.parse_atcf(btxt)
            sys_["hist"], fix = _bdeck_track(brows)
            why = _bdeck_is_another_storm(fix, sys_)
            if why:
                logger.info("storm globe: %s b-deck not drawn -- %s (an "
                            "earlier system on a recycled number)", sid, why)
                sys_["hist"], fix, brows = [], None, []
            _mv = _motion(brows)
            if _mv:
                sys_["mdir"], sys_["mkt"] = _mv["mdir"], _mv["mkt"]
                sys_["mdeg"] = _mv["deg"]
            if fix is not None:
                sys_["radii"] = _wind_radii(brows, fix["cycle"])
                # THE NEWER OF THE TWO FIXES IS THE MARKER. The feed's
                # position is the latest advisory's and the deck's is the
                # latest BEST, and either can be in front: NHC advises on
                # threes and writes the b-deck on sixes, so the advisory
                # usually leads -- but a deck posted while the next advisory
                # is being written leads instead. This said so from the
                # start and only ever backfilled a missing position; the
                # comparison is now actually made.
                ft = _iso_utc(sys_.get("fix_t"))
                ahead = ft is not None and fix["cycle"] > ft
                if sys_.get("lat") is None or sys_.get("lon") is None or ahead:
                    sys_["lat"], sys_["lon"] = _f(fix["lat"]), _f(fix["lon"])
                    if ahead:
                        # ...and the marker's clock moves with it, or the
                        # readout dates the new position by the old fix.
                        sys_["fix_t"] = fix["cycle"].strftime(
                            "%Y-%m-%dT%H:%M:%SZ")
                # An intensity the deck did not analyze is not an intensity
                # of None: where the newer fix is silent, the advisory's
                # number stands.
                for k in ("vmax", "mslp"):
                    v = _f(fix[k], 0)
                    if v is not None and (ahead or sys_.get(k) is None):
                        sys_[k] = v
            # ...and the track is drawn all the way to wherever that left
            # the marker, so the storm sits on the end of its own line
            # rather than a fix ahead of it.
            sys_["hist"] = _join_fix(sys_["hist"], sys_.get("lat"),
                                     sys_.get("lon"), sys_.get("vmax"))
    except Exception as e:                                     # noqa: BLE001
        logger.info("storm globe: %s b-deck unavailable (%s)", sid, e)
    try:
        # The archive first: the tropical plotters splice HAFS, the GFS
        # tracker, COAMPS-TC, ECMWF and the house aids from their own feeds
        # and archive the result, which for a JTWC storm routinely carries
        # eight aids where the aggregated public deck carries none.
        #
        # BUT THE PUBLIC DECK IS THE BASE, and the archive only ADDS to it.
        # The archive is a snapshot taken whenever a plotter last ran, and
        # taking it INSTEAD of the live deck froze the official forecast at
        # that moment: on 2026-09-21 POLO's archive held the 00Z OFCL while
        # the public deck and NHC's cone were already on 06Z, so the globe
        # drew a 00Z line inside a 06Z cone. Same union tc_discussion makes:
        # public rows first, archive rows only where the public deck has no
        # row of that identity.
        arows = []
        live = tc_discussion.fetch_adeck(sid)
        if live:
            arows = tc_discussion.parse_atcf(live)
        spliced = tc_discussion.spliced_adeck(sid)
        if spliced and spliced[0]:
            def _key(r):
                return (r["cycle"], r["tech"], r["tau"], r.get("rad"))
            have = {_key(r) for r in arows}
            arows = arows + [r for r in tc_discussion.parse_atcf(spliced[0])
                             if _key(r) not in have]
        fcst, age_h, fr34, fcyc = [], None, {}, None
        # The whole forecast wind field, not just its 34 kt edge. The
        # envelope only ever needed the outer threshold; drawing the RINGS
        # tau by tau is the advisory's own picture of how the damaging wind
        # grows and shrinks along the track, and that needs all three.
        fr_all = {}
        if arows:
            fcst, cyc = _forecast_track(arows)
            fcyc = cyc if fcst else None
            age_h = _hours_since(cyc)
            if cyc is not None:
                fr34 = _ofcl_radii(arows, cyc, 34)
                fr_all = {str(rad): _ofcl_radii(arows, cyc, rad)
                          for rad in (34, 50, 64)}
            # The guidance cycle is chosen on its OWN evidence rather than
            # taken from the official track: for the JTWC basins there is no
            # official row in the deck at all, and keying the plume off one
            # would have drawn nothing over a live 70-member ensemble.
            gcyc = _guidance_cycle(arows)
            gage = _hours_since(gcyc)
            mem = _members(arows, gcyc) if gcyc is not None else []
            # The plume gets BOTH gates the official forecast gets. Dolly
            # is why: its models kept running twenty hours after NHC's last
            # advisory, so the clock alone let a plume through that started
            # where the storm had been the previous evening. A spread drawn
            # from a superseded position is noise wearing the authority of
            # a forecast.
            gok = bool(mem) and (gage is None or gage <= GUIDANCE_MAX_AGE_H)
            if gok:
                gok, gwhy = _members_anchored(mem, sys_.get("lat"),
                                              sys_.get("lon"))
            if gok:
                sys_["members"] = mem
                sys_["cycle"] = gcyc.strftime("%d/%HZ")
            elif mem:
                sys_["guidance_stale_h"] = (round(gage, 1)
                                            if gage is not None else None)
        if not fcst:
            fcst, age_h = _jtwc_forecast(sid, sys_["basin"])
        # How far the fix has moved on from the forecast's hour 0: an
        # intermediate advisory is measured against the forecast's own
        # position for its hour, not against where the storm was at the
        # synoptic time (see _forecast_is_current).
        lead_h = 0.0
        ft = _iso_utc(sys_.get("fix_t"))
        if fcyc is not None and ft is not None:
            lead_h = max(0.0, (ft - fcyc).total_seconds() / 3600.0)
        ok, why = _forecast_is_current(fcst, age_h, sys_.get("lat"),
                                       sys_.get("lon"), lead_h)
        if not ok:
            if fcst:
                # The reader gets told, on the storm, why the line they
                # expect is not there.
                sys_["no_fcst"] = why
                logger.info("storm globe: %s forecast withheld (%s)",
                            sid, why)
            fcst = []
        # ONE INITIAL SPOT, and it is the marker's. AFTER the currency
        # tests, never before: the anchor gate above measures the deck's own
        # hour 0 against the fix, and moving it first would answer that
        # question with itself and let a superseded forecast through.
        n0 = len(fcst)
        fcst = _anchor_at_fix(fcst, sys_.get("lat"), sys_.get("lon"),
                              sys_.get("vmax"))
        if fcst and n0 != len(fcst):
            logger.info("storm globe: %s hour 0 moved to the current fix; "
                        "%d forecast point(s) already passed", sid,
                        n0 - len(fcst))
        # ...and hour 0's wind field moves with it. When the fix is newer
        # than the forecast's cycle, the OFCL hour-0 radii are the older
        # synoptic hour's analysis, and the deck's own analysis at the fix
        # is the one that belongs under the storm. Only the thresholds the
        # analysis has: a storm that has lost its 64 kt wind has no ring.
        if fcyc is not None and lead_h > 0 and any(
                sys_["radii"].get(k) for k in ("34", "50", "64")):
            for key in ("34", "50", "64"):
                tbl = fr_all.setdefault(key, {})
                q = sys_["radii"].get(key)
                if q and any(q):
                    tbl[0] = [(x or 0.0) for x in q]
                else:
                    tbl.pop(0, None)
            if fr34:
                fr34 = dict(fr_all["34"])
        # Each forecast point carries the wind field NHC forecast FOR it.
        # Only the thresholds that tau actually has: an absent 64 kt row is
        # "no hurricane-force wind forecast then", which is a real answer
        # and must not be drawn as a ring of zero.
        def _fr_at(tau):
            out = {}
            for key in ("34", "50", "64"):
                q = (fr_all.get(key) or {}).get(int(tau))
                if q and any(q):
                    out[key] = [(x or 0.0) for x in q]
            return out
        sys_["fcst"] = [{"tau": p["tau_h"], "lon": _f(p["lon"]),
                         "lat": _f(p["lat"]), "vmax": _f(p["vmax_kt"], 0),
                         "radii": _fr_at(p["tau_h"]),
                         "pt": (p.get("type") or "") in POST_TROP_TYPES,
                         "st": (p.get("type") or "") in SUBTROP_TYPES}
                        for p in fcst]
        if fcst:
            # The cone rides the forecast it belongs to: with no current
            # forecast there is nothing for a cone to be the uncertainty OF,
            # and `<sid>_5day_latest.zip` would happily hand over the last
            # one this storm ever had.
            if sys_["basin"] in ("AL", "EP", "CP"):
                sys_["cone"], corg = _nhc_cone(sid, sys_.get("adv"))
                sys_["cone_src"] = "NHC" if sys_["cone"] else ""
                # ...AND IT HAS TO START WHERE THE STORM IS. The package
                # carries the position it was drawn from, so this is a
                # measurement rather than an assumption: a cone whose own
                # hour 0 is not the fix under the glyph is one advisory
                # behind everything else on the map, and the reader is
                # told rather than left to see it as a drawing error.
                if sys_["cone"] and corg and sys_.get("lat") is not None:
                    lag = _haversine_nm(sys_["lat"], sys_["lon"],
                                        corg[1], corg[0])
                    if lag > CONE_LAG_NM:
                        sys_["cone_lag_nm"] = int(round(lag))
                        logger.info("storm globe: %s cone is %d nm behind "
                                    "the current fix (adv %s)", sid, lag,
                                    sys_.get("adv"))
            if not sys_["cone"]:
                sys_["cone"] = _swept_cone(fcst, sys_["basin"])
                sys_["cone_src"] = "approx" if sys_["cone"] else ""
            # The 34 kt envelope. NHC forecasts the wind field tau by tau,
            # so where it does the radii are the OFFICIAL ones. The JTWC
            # basins publish no OFCL row at all, so the latest ANALYZED
            # radii are carried forward instead -- which is what the decks
            # themselves fall back to ("INITIAL WIND RADII BASIS:
            # PERSISTENCE"), and the payload says which it used so the
            # readout can too.
            src = "forecast"
            if not fr34 and sys_["radii"].get("34"):
                fr34 = {int(p["tau_h"]): [(q or 0.0) for q in
                                          sys_["radii"]["34"]]
                        for p in fcst}
                src = "persist"
            if fr34:
                # ON THE ANCHORED TRACK, which is now the only one there
                # is. This block used to anchor its own copy while the drawn
                # line kept the deck's hour 0 -- the envelope had to, or
                # NHC's cone poked outside it near the storm, and the line
                # was left alone out of deference to whose forecast it is.
                # Deference drew two initial positions (see _anchor_at_fix),
                # so both now start from the same fix and cannot disagree.
                env_fcst = fcst
                env_r34 = dict(fr34)
                if 0 not in env_r34 and sys_["radii"].get("34"):
                    env_r34[0] = [(q or 0.0) for q in sys_["radii"]["34"]]
                sys_["r34"] = _wind_envelope(env_fcst, sys_["basin"],
                                             env_r34, cone=sys_.get("cone"))
                sys_["r34_src"] = src if sys_["r34"] else ""
                # How far the wind field was actually FORECAST, when the
                # track runs past it. The envelope covers the whole cone;
                # the reader is told which part of it is held rather than
                # forecast.
                last_r, last_f = max(fr34), max(p["tau_h"] for p in fcst)
                if sys_["r34"] and last_r < last_f:
                    sys_["r34_hold"] = int(last_r)
    except Exception as e:                                     # noqa: BLE001
        logger.info("storm globe: %s guidance unavailable (%s)", sid, e)
    return sys_


# ---------------------------------------------------------------------------
# WHAT THE WARNING AGENCY ACTUALLY SAID
# ---------------------------------------------------------------------------
# The basin outlooks, for systems that have no advisory of their own. An
# invest IS the outlook's subject -- "a tropical wave over the central
# Atlantic ... 30 percent through 7 days" is the only official prose that
# exists about it -- so a right-click on one goes here rather than coming
# back empty.
_TWO_URL = {
    "AL": "https://www.nhc.noaa.gov/text/MIATWOAT.shtml",
    "EP": "https://www.nhc.noaa.gov/text/MIATWOEP.shtml",
    "CP": "https://www.nhc.noaa.gov/text/HFOTWOCP.shtml",
}
# JTWC issues its outlook as TWO bulletins, not one, and they split by
# geography rather than by hemisphere:
#
#   ABPW10  "WESTERN AND SOUTH PACIFIC OCEANS" — the West Pacific (180 to
#           the Malay Peninsula) and the South Pacific (South America to
#           135E)
#   ABIO10  "INDIAN OCEAN" — the North Indian Ocean (Malay Peninsula west
#           to Africa) and the South Indian Ocean (135E west to Africa)
#
# So the Southern Hemisphere is cut at 135E and belongs to whichever
# bulletin's box it falls in. The first cut served ABPW10 to everything,
# which handed a Bay of Bengal invest a West Pacific bulletin that does not
# mention it.
_ABPW_URL = fb_jtwc_stwa.URLS["ABPW10"]
_ABIO_URL = fb_jtwc_stwa.URLS["ABIO10"]


def jtwc_outlook_url(basin, lon=None):
    """Which JTWC bulletin actually covers this system."""
    b = (basin or "").strip().upper()
    if b == "IO":
        return _ABIO_URL
    if b == "SH":
        try:
            v = ((float(lon) + 180.0) % 360.0) - 180.0
        except (TypeError, ValueError):
            return _ABPW_URL          # unplaceable: the bigger box
        return _ABIO_URL if 0.0 <= v < 135.0 else _ABPW_URL
    return _ABPW_URL


def _clean_product(text):
    """A WMO text product, with the web page's leftovers off the front.

    The NHC text pages are HTML wrappers around a <pre>, and the wrapper's
    navigation ("en Español") survives the tag strip and lands above the
    WMO header. Everything from the header on is the product.
    """
    t = (text or "").replace("\r\n", "\n").strip()
    m = re.search(r"^[A-Z]{4}\d{2}\s+[A-Z]{4}\s+\d{6}", t, re.M)
    if m and m.start() < 400:
        t = t[m.start():]
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def _fetch_jtwc_outlook(url, timeout=20):
    """JTWC's Significant Tropical Weather Advisory — the JTWC-basin twin of
    NHC's outlook, and the only prose that covers a bare invest. The same
    bulletin the suspect-area rings are read from (fb_jtwc_stwa), fetched
    by the same function."""
    which = next((k for k, u in fb_jtwc_stwa.URLS.items() if u == url),
                 "ABPW10")
    return fb_jtwc_stwa.fetch(which, timeout=timeout)


def official_text(storm, timeout=20):
    """Everything the warning agency has written about ONE system, now.

    Fetched at ASK TIME rather than baked into the page: these products roll
    on the six-hourly warning cycle and the map on screen may be an hour
    old, so a discussion carried in the payload would routinely be a cycle
    behind the storm drawn next to it.

    Returns a list of {title, body, age_h, source} — newest product first,
    empty when the agency has published nothing. Each entry's `age_h` comes
    from the product's own WMO header, because a six-hour-old discussion can
    be behind FrostByte's satellite reads rather than ahead of them and the
    reader has to be able to see which.

    Both agencies' products are US Government works and carry no copyright.
    They are shown verbatim and attributed, never paraphrased into the app's
    own voice: the reader is asking what NHC said, not what we make of it.
    """
    import tc_discussion as td
    sid = str(storm.get("id") or "")
    basin = (storm.get("basin") or sid[:2]).upper()
    # By BASIN, so a Caribbean system found in the NRL list is not asked of
    # JTWC. `agency` on the payload already says the same thing; this reads
    # it from the id so the function is right about a storm dict assembled
    # anywhere else too.
    agency = warning_agency(basin) or storm.get("agency") or ""
    nhc_side = agency in ("NHC", "CPHC")
    out = []

    def _add(title, body, source):
        body = _clean_product(body)
        if len(body) < 40:
            return
        out.append({"title": title, "body": body, "source": source,
                    "age_h": td._product_age_h(body)})

    if not storm.get("invest"):
        if nhc_side:
            try:
                _add("Forecast Discussion",
                     td.fetch_advisory_text(storm.get("disc_url") or "",
                                            timeout=timeout),
                     f"{agency} / NWS")
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: %s discussion failed (%s)", sid, e)
            try:
                _add("Public Advisory",
                     td.fetch_advisory_text(storm.get("adv_url") or "",
                                            timeout=timeout),
                     f"{agency} / NWS")
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: %s advisory failed (%s)", sid, e)
        else:
            try:
                _add("Prognostic Reasoning",
                     td.fetch_official_reasoning(sid, "JTWC", timeout=timeout),
                     "JTWC")
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: %s reasoning failed (%s)", sid, e)
            try:
                _add("Warning", td.fetch_jtwc_warning(sid, timeout=timeout),
                     "JTWC")
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: %s warning failed (%s)", sid, e)

    # A Formation Alert box asks for the alert itself, ahead of the outlook
    # that points at it.
    if storm.get("tcfa_url"):
        _add("Formation Alert", _fetch_jtwc_tcfa(storm["tcfa_url"], timeout),
             "JTWC")

    # The basin outlook: the whole answer for an invest, and a useful last
    # resort for a named system whose own products did not come back.
    if not out or storm.get("invest"):
        if basin in _TWO_URL:
            try:
                _add("Tropical Weather Outlook",
                     td.fetch_advisory_text(_TWO_URL[basin], timeout=timeout),
                     f"{agency or 'NHC'} / NWS")
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: outlook failed (%s)", e)
        else:
            _add("Significant Tropical Weather Advisory",
                 _fetch_jtwc_outlook(
                     jtwc_outlook_url(basin, storm.get("lon")), timeout),
                 "JTWC")
    return out


# ---------------------------------------------------------------------------
# WHERE NOTHING IS SPINNING YET
# ---------------------------------------------------------------------------
# Which basin a TWO text is, by the product it names. The zip calls its text
# files two_atl_text / two_pac_text, and the DBF calls the same basins
# "Atlantic" and "Pacific" -- the product id is the one name all three share.
_TWO_BASIN = {"MIATWOAT": "Atlantic", "MIATWOEP": "Pacific",
              "HFOTWOCP": "Central Pacific"}
# The zones NHC and CPHC stamp an outlook in, as hours from UTC.
_TZ_H = {"EDT": -4, "EST": -5, "AST": -4, "CDT": -5, "CST": -6, "MDT": -6,
         "MST": -7, "PDT": -7, "PST": -8, "HDT": -9, "HST": -10,
         "UTC": 0, "GMT": 0}
_MON = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct",
     "Nov", "Dec"), start=1)}


def _rtf_plain(text):
    """The zip names its outlook text .rtf and ships plain text. If a real
    RTF ever turns up under that name, strip it to its words rather than
    showing control codes."""
    t = text or ""
    if not t.lstrip().startswith("{\\rtf"):
        return t
    t = re.sub(r"\\pard?\b ?", "\n", t)
    t = re.sub(r"\\'[0-9a-fA-F]{2}", "", t)
    t = re.sub(r"\\[a-zA-Z]+-?\d* ?", "", t)
    return re.sub(r"[{}]", "", t)


_SEVEN_DAY_RE = re.compile(r"Formation chance through 7 days", re.I)


def outlook_paragraphs(text):
    """What a Tropical Weather Outlook SAYS about each numbered area.

    NHC's graphical outlook draws an area and gives it a number; the text
    outlook says what it is ("An area of low pressure could form well
    offshore of southwestern Mexico...") under the same number. The copy of
    the text inside gtwo_shapefiles.zip is the only one that NUMBERS its
    paragraphs -- the web page's copy drops the "1." -- and it is from the
    same issuance as the polygons beside it, so the words can be tied to
    the shape they describe with no guessing and no race against a newer
    outlook.

    Returns {"product", "basin", "office": [lines], "issued_local",
    "issued" (ISO UTC or ""), "scope", "forecaster",
    "areas": {"1": {"title", "body"}}} -- body verbatim, NHC's own line
    breaks, formation-chance bullets included.
    """
    t = _rtf_plain(text).replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln.rstrip() for ln in t.split("\n")]
    out = {"product": "", "basin": "", "office": [], "issued_local": "",
           "issued": "", "scope": "", "forecaster": "", "areas": {}}
    m = re.search(r"\b(MIATWO(?:AT|EP)|HFOTWOCP)\b", t[:400])
    if m:
        out["product"] = m.group(1)
        out["basin"] = _TWO_BASIN[m.group(1)]
    title_at = next((i for i, ln in enumerate(lines)
                     if re.match(r"^\s*(?:Special )?Tropical Weather Outlook\s*$",
                                 ln, re.I)), None)
    time_re = re.compile(r"^\s*(\d{3,4})\s+(AM|PM)\s+([A-Z]{2,4})\s+[A-Za-z]{3}"
                         r"\s+([A-Za-z]{3})\s+(\d{1,2})\s+(\d{4})\s*$")
    start = 0
    if title_at is not None:
        for i in range(title_at + 1, min(len(lines), title_at + 8)):
            tm = time_re.match(lines[i])
            if tm:
                out["office"] = [ln.strip() for ln in lines[title_at + 1:i]
                                 if ln.strip()]
                out["issued_local"] = lines[i].strip()
                out["issued"] = _local_to_iso(*tm.groups())
                start = i + 1
                break
    heading = re.compile(r"^\s*(\d{1,2})\.\s+(.{1,90}?):\s*(.*)$")
    i = start
    while i < len(lines):
        ln = lines[i]
        if not out["scope"] and re.match(r"^\s*For the .+:\s*$", ln):
            out["scope"] = ln.strip().rstrip(":")
        fm = re.match(r"^\s*Forecasters?\s+(.+?)\s*$", ln)
        if fm:
            out["forecaster"] = fm.group(1)
        hm = heading.match(ln)
        if not hm:
            i += 1
            continue
        num = hm.group(1)
        body = [hm.group(3).strip()] if hm.group(3).strip() else []
        i += 1
        # An area runs to the next area's number, not to the first blank
        # line. On a landfall day NHC writes an area in two paragraphs --
        # the watch/warning and recon words after a blank line, the second
        # one opening with the SAME number again ("1. Interests along the
        # southwest Louisiana and Upper Texas coasts should monitor...",
        # "1. * Formation chance through 48 hours") -- and stopping at the
        # blank line lost that paragraph and both odds lines from a card
        # that calls its text verbatim: 10 of 335 archived issuances.
        while i < len(lines):
            nxt = lines[i]
            if re.match(r"^\s*(\$\$|&&|Forecasters?\b)", nxt):
                break
            again = re.match(r"^\s*(\d{1,2})\.\s+", nxt)
            if again and again.group(1) != num and heading.match(nxt):
                break
            if not nxt.strip():
                if body and body[-1]:
                    body.append("")
                i += 1
                continue
            if again and again.group(1) == num:
                nxt = nxt[again.end():]
            body.append(nxt.strip())
            i += 1
        # ...and a paragraph after the area's last odds line belongs to no
        # area: the High Seas note under the last one. An area with no odds
        # line at all keeps only its first paragraph, as it always did.
        last = max((k for k, b in enumerate(body)
                    if _SEVEN_DAY_RE.search(b)), default=None)
        if last is not None:
            body = body[:last + 1]
        elif "" in body:
            body = body[:body.index("")]
        while body and not body[-1]:
            body.pop()
        out["areas"][num] = {"title": hm.group(2).strip(),
                             "body": "\n".join(body)}
    return out


def _local_to_iso(hhmm, ampm, zone, mon, day, year):
    """'1100', 'AM', 'PDT', 'Sep', '16', '2026' -> '2026-09-16T18:00Z', or
    '' when the zone or month is not one this knows."""
    off = _TZ_H.get(zone.upper())
    month = _MON.get(mon[:1].upper() + mon[1:3].lower())
    if off is None or month is None:
        return ""
    h, mi = int(hhmm[:-2]), int(hhmm[-2:])
    if ampm.upper() == "PM" and h != 12:
        h += 12
    if ampm.upper() == "AM" and h == 12:
        h = 0
    try:
        loc = datetime(int(year), month, int(day), h, mi)
    except ValueError:
        return ""
    return (loc - timedelta(hours=off)).strftime("%Y-%m-%dT%H:%MZ")


def _risk_word(v):
    """The DBF's RISK2DAY/RISK7DAY in the outlook's own words."""
    w = str(v or "").strip()
    return "near zero" if w.lower() == "nearzero" else w.lower()


def genesis_areas(timeout=25):
    """NHC's graphical outlook: the genesis areas and the 0% points.

    tropical_outlook_atl reads the same zip and keeps only its own basin;
    a world map wants all of them, so this filters nothing and carries the
    BASIN attribute through for the readout. Both windows ride: the 7-day
    odds are what the outlook headlines, the 2-day are what decides whether
    anyone is up tonight.

    The MOTION LINES ride too — NHC's own arrow from the X to the area it
    is expected to move into. The rule the drawn outlook already states,
    kept verbatim here: they only publish a line when they mean it, most
    areas ship none, and anything synthesized instead (an X-to-centroid
    arc, say) is a forecast movement NHC never issued. A missing line means
    NO arrow.
    """
    import requests
    try:
        import shapefile                                   # pyshp
    except Exception:                                          # noqa: BLE001
        logger.info("storm globe: pyshp missing; genesis areas skipped")
        return {"areas": [], "points": [], "lines": [], "text": {}}
    out = {"areas": [], "points": [], "lines": [], "text": {}}
    try:
        r = requests.get("https://www.nhc.noaa.gov/xgtwo/gtwo_shapefiles.zip",
                         headers=_HDRS, timeout=timeout)
        if r.status_code != 200:
            return out
        with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
            names = zf.namelist()

            def _reader(prefix):
                base = next((n[:-4] for n in names
                             if n.startswith(prefix) and n.endswith(".shp")),
                            None)
                if base is None:
                    return None, []
                sf = shapefile.Reader(
                    shp=io.BytesIO(zf.read(base + ".shp")),
                    dbf=io.BytesIO(zf.read(base + ".dbf")),
                    shx=io.BytesIO(zf.read(base + ".shx")))
                return sf, [f[0] for f in sf.fields[1:]]

            sf, fields = _reader("gtwo_areas_")
            if sf is not None:
                def _pct(rec, key):
                    if key not in fields:
                        return None
                    v = rec[fields.index(key)]
                    try:
                        return int(str(v).replace("%", "").strip() or 0)
                    except (TypeError, ValueError):
                        return None
                def _area_id(rec):
                    """NHC's AREA tag ('1', '2'...), the only thing tying a
                    polygon, its X and its motion line together. Two areas
                    routinely share a formation chance, so the odds alone
                    cannot pair them."""
                    if "AREA" not in fields:
                        return ""
                    return str(rec[fields.index("AREA")]).strip()

                for sh, rec in zip(sf.shapes(), sf.records()):
                    if not sh.points:
                        continue
                    parts = list(sh.parts) + [len(sh.points)]
                    for a, b in zip(parts, parts[1:]):
                        ring = sh.points[a:b]
                        if len(ring) < 3:
                            continue
                        bsn = (str(rec[fields.index("BASIN")]).strip()
                               if "BASIN" in fields else "")
                        out["areas"].append({
                            "pts": [[round(float(x), 2), round(float(y), 2)]
                                    for x, y in ring],
                            "d2": _pct(rec, "PROB2DAY"),
                            "d7": _pct(rec, "PROB7DAY"),
                            "r2": _risk_word(rec[fields.index("RISK2DAY")]
                                             if "RISK2DAY" in fields else ""),
                            "r7": _risk_word(rec[fields.index("RISK7DAY")]
                                             if "RISK7DAY" in fields else ""),
                            "basin": bsn,
                            "area": _area_id(rec),
                        })
            sf, fields = _reader("gtwo_points_")
            if sf is not None:
                for sh, rec in zip(sf.shapes(), sf.records()):
                    if not sh.points:
                        continue
                    x, y = sh.points[0]

                    def _p(key):
                        if key not in fields:
                            return None
                        try:
                            return int(str(rec[fields.index(key)])
                                       .replace("%", "").strip() or 0)
                        except (TypeError, ValueError):
                            return None
                    out["points"].append({
                        "lon": round(float(x), 2), "lat": round(float(y), 2),
                        "d2": _p("PROB2DAY"), "d7": _p("PROB7DAY"),
                        "r2": _risk_word(rec[fields.index("RISK2DAY")]
                                         if "RISK2DAY" in fields else ""),
                        "r7": _risk_word(rec[fields.index("RISK7DAY")]
                                         if "RISK7DAY" in fields else ""),
                        "basin": (str(rec[fields.index("BASIN")]).strip()
                                  if "BASIN" in fields else ""),
                        "area": (str(rec[fields.index("AREA")]).strip()
                                 if "AREA" in fields else ""),
                    })
            sf, fields = _reader("gtwo_lines_")
            if sf is not None:
                # Where each area's X is, so the arrow can be pointed
                # DOWNSTREAM: NHC's vertex order is not guaranteed, and an
                # arrow drawn backwards says the disturbance is heading for
                # where it already is.
                # Keyed on BASIN + AREA, not AREA alone: NHC numbers its
                # areas per basin, so "1" is both a Gulf disturbance and one
                # off Mexico on the same day, and the bare number would let
                # a Pacific X decide which way an Atlantic arrow points.
                xs = {(p.get("basin", ""), p["area"]): (p["lon"], p["lat"])
                      for p in out["points"] if p.get("area")}
                for sh, rec in zip(sf.shapes(), sf.records()):
                    if not sh.points:
                        continue
                    aid = (str(rec[fields.index("AREA")]).strip()
                           if "AREA" in fields else "")
                    bsn = (str(rec[fields.index("BASIN")]).strip()
                           if "BASIN" in fields else "")
                    track = [(float(x), float(y)) for x, y in sh.points]
                    if len(track) < 2:
                        continue
                    x0 = xs.get((bsn, aid))
                    if x0 is not None:
                        head = ((track[0][0] - x0[0]) ** 2
                                + (track[0][1] - x0[1]) ** 2)
                        tail = ((track[-1][0] - x0[0]) ** 2
                                + (track[-1][1] - x0[1]) ** 2)
                        if tail < head:
                            track.reverse()
                    # 300 vertices is far more than any arrow shows; thin
                    # them, but always keep the last so the head lands
                    # where NHC put it (the drawn outlook's own rule).
                    step = max(1, len(track) // 24)
                    pts = track[::step]
                    if pts[-1] != track[-1]:
                        pts.append(track[-1])
                    out["lines"].append({
                        "pts": [[round(x, 2), round(y, 2)] for x, y in pts],
                        "area": aid, "basin": bsn,
                    })
            # WHAT THE OUTLOOK SAYS about each area, from the same zip.
            # One text per basin; the file name carries the issuance stamp
            # the shapes carry, and the product id says which basin it is.
            for n in names:
                if not re.match(r"two_\w+_text_", os.path.basename(n)):
                    continue
                try:
                    txt = zf.read(n).decode("utf-8", "replace")
                except Exception:                              # noqa: BLE001
                    continue
                par = outlook_paragraphs(txt)
                key = par["basin"] or (
                    "Atlantic" if "_atl_" in n else
                    "Central Pacific" if "_cp" in n else
                    "Pacific" if "_pac_" in n else "")
                if not key:
                    continue
                if not par["issued"]:
                    st = re.search(r"_(\d{12})\.", n)
                    if st:
                        v = st.group(1)
                        par["issued"] = (f"{v[:4]}-{v[4:6]}-{v[6:8]}T"
                                         f"{v[8:10]}:{v[10:12]}Z")
                par["basin"] = key
                out["text"][key] = par
    except Exception as e:                                     # noqa: BLE001
        logger.warning("storm globe: genesis outlook unavailable (%s: %s)",
                       type(e).__name__, e)
    _tie_words_to_shapes(out)
    return out


def _tie_words_to_shapes(gt):
    """Stamp every area and X with where its words are and which office's
    outlook covers it, so the page needs no rule of its own for either.

    `tkey` names the entry in gt["text"] whose numbered paragraph IS this
    area -- matched on basin AND number, because NHC numbers per basin and
    "1" is a Gulf low and a Mexican one on the same day. No paragraph under
    that number means no tkey: the page says the words did not come with
    the shapes rather than borrowing another basin's paragraph 1.

    `office` is who wrote those words, and `atcf` the basin code a
    right-click asks the whole outlook of -- both read off the PRODUCT the
    words came in. Since 2025 the zip's Pacific text is NHC's MIATWOEP,
    scoped "east of 180 longitude" and numbered across the eastern and
    central Pacific, so an area west of 140W quoting it is NHC's paragraph
    and its whole outlook is MIATWOEP; crediting CPHC (and fetching
    HFOTWOCP, whose paragraphs carry no numbers) put the wrong office over
    NHC's words. Only a Pacific shape whose words did not come falls back
    on the water: CP west of 140W, EP east of it.

    That longitude is taken once per basin and area -- the X's where there
    is one, else the polygon's mean -- so an area and its own X can never
    name two offices.
    """
    texts = gt.get("text", {})
    lut = {k.lower(): k for k in texts}
    shapes = list(gt.get("areas", [])) + list(gt.get("points", []))

    def _id(shape):
        return (str(shape.get("basin") or "").lower(),
                str(shape.get("area") or ""))

    where = {}
    for shape in gt.get("points", []):
        if shape.get("lon") is not None:
            where.setdefault(_id(shape), shape["lon"])
    for shape in gt.get("areas", []):
        xs = [p[0] for p in shape.get("pts") or []]
        if xs:
            where.setdefault(_id(shape), sum(xs) / len(xs))
    for shape in shapes:
        key = lut.get(str(shape.get("basin") or "").lower())
        shape["tkey"] = (key if key and str(shape.get("area") or "")
                         in texts[key]["areas"] else "")
        product = texts[key].get("product", "") if shape["tkey"] else ""
        b = str(shape.get("basin") or "").lower()
        if "atlantic" in b or product == "MIATWOAT":
            atcf = "AL"
        elif product == "MIATWOEP":
            atcf = "EP"
        elif product == "HFOTWOCP" or "central" in b:
            atcf = "CP"
        else:
            atcf = "CP" if where.get(_id(shape), 0.0) < -140.0 else "EP"
        shape["atcf"] = atcf
        shape["office"] = ("CPHC" if product == "HFOTWOCP"
                           or (not product and atcf == "CP") else "NHC")


# JTWC's ring. The bulletin gives a POINT and a 24 h rating and never a
# size, so the ring is a symbol, not a claim about extent -- and it is the
# West Pacific outlook chart's own symbol, 2.3 degrees about the position
# (tropical_outlook_wpac draws Circle(radius=2.3)), so the chart and the
# globe draw the same circle around the same invest.
JTWC_RING_NM = 2.3 * 60.0


def _nm_ring(lon, lat, nm, n=48):
    """A true circle `nm` nautical miles about a point, as a closed ring.

    Longitudes run CONTINUOUSLY about the center rather than folding at
    +/-180: a ring round an invest at 178E crosses the date line, and a
    ring folded there is two slivers the viewer would fill as one polygon
    spanning the planet."""
    d = nm / 3440.065
    la1, lo1 = math.radians(lat), math.radians(lon)
    ring = []
    for k in range(n + 1):
        b = 2.0 * math.pi * k / n
        la2 = math.asin(math.sin(la1) * math.cos(d)
                        + math.cos(la1) * math.sin(d) * math.cos(b))
        lo2 = lo1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(la1),
                               math.cos(d) - math.sin(la1) * math.sin(la2))
        ring.append([round(math.degrees(lo2), 3),
                     round(math.degrees(la2), 3)])
    return ring


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%MZ") if dt else ""


# ---- the Formation Alert's box ----------------------------------------------
def _bearing(lat1, lon1, lat2, lon2):
    """Initial great-circle bearing, degrees clockwise from north."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = (math.cos(p1) * math.sin(p2)
         - math.sin(p1) * math.cos(p2) * math.cos(dl))
    return math.degrees(math.atan2(y, x))


def _destination(lat, lon, bearing, nm):
    """The point `nm` nautical miles from (lat, lon) along `bearing`."""
    d = nm / 3440.065
    p1, l1, b = math.radians(lat), math.radians(lon), math.radians(bearing)
    p2 = math.asin(math.sin(p1) * math.cos(d)
                   + math.cos(p1) * math.sin(d) * math.cos(b))
    l2 = l1 + math.atan2(math.sin(b) * math.sin(d) * math.cos(p1),
                         math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), math.degrees(l2)


def _along(a, b, f):
    """The point a fraction `f` of the way from a to b on the great circle."""
    p1, l1 = math.radians(a[0]), math.radians(a[1])
    p2, l2 = math.radians(b[0]), math.radians(b[1])
    v1 = (math.cos(p1) * math.cos(l1), math.cos(p1) * math.sin(l1),
          math.sin(p1))
    v2 = (math.cos(p2) * math.cos(l2), math.cos(p2) * math.sin(l2),
          math.sin(p2))
    om = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(v1, v2)))))
    if om < 1e-9:
        return a
    k1, k2 = math.sin((1 - f) * om) / math.sin(om), math.sin(f * om) / math.sin(om)
    x, y, z = (k1 * u + k2 * w for u, w in zip(v1, v2))
    return (math.degrees(math.atan2(z, math.hypot(x, y))),
            math.degrees(math.atan2(y, x)))


def _continuous(pts):
    """[lon, lat] points with no jump across the date line: each longitude
    taken within 180 degrees of the one before it."""
    out = []
    for lon, lat in pts:
        if out:
            while lon - out[-1][0] > 180.0:
                lon -= 360.0
            while lon - out[-1][0] < -180.0:
                lon += 360.0
        out.append([round(lon, 3), round(lat, 3)])
    return out


def _tcfa_box(line, half_nm, n=12):
    """JTWC's Formation Alert box as JTWC draws it: every point within
    `half_nm` either side of the great-circle line from its first point to
    its second, a rotated rectangle whose SHORT sides sit on the two points
    (checked against JTWC's own TCFA graphic for 99W on 2020-10-27).

    Returns (ring, axis) as [lon, lat] lists: the closed box, and the
    centerline JTWC draws inside it. Each side is walked along the line
    rather than joined corner to corner, so a long box bends with the
    sphere instead of cutting a chord."""
    a, b = line
    axis, left, right = [], [], []
    for k in range(n + 1):
        p = _along(a, b, k / n)
        if k < n:
            brg = _bearing(p[0], p[1], b[0], b[1])
        else:
            brg = (_bearing(b[0], b[1], a[0], a[1]) + 180.0) % 360.0
        axis.append((p[1], p[0]))
        la, lo = _destination(p[0], p[1], brg - 90.0, half_nm)
        left.append((lo, la))
        la, lo = _destination(p[0], p[1], brg + 90.0, half_nm)
        right.append((lo, la))
    ring = left + right[::-1] + left[:1]
    return _continuous(ring), _continuous(axis)


# An alert is only believed where the bulletin points at it. JTWC reuses
# invest numbers all season, so the product file for 99W can still hold an
# earlier 99W's alert -- and its stamps carry no month to catch that with.
# So the alert must be the one the bulletin references (issued no earlier
# than the reference, and not more than this long after it, for a reissue
# the bulletin has not caught up with), still inside its own "reissued,
# upgraded or cancelled by" time, and about THIS disturbance.
TCFA_REISSUE_H = 36.0
TCFA_LAPSE_GRACE_H = 3.0
TCFA_MATCH_NM = 450.0
# An alert whose SUBJ names another invest is still this one's when its
# circulation center sits on the bulletin's position: the file came from
# this invest's own address, and JTWC has typed "(INVEST 95W)" over remarks
# about 96W.
TCFA_SAME_CENTER_NM = 60.0


def _item_readings(item):
    """Where the bulletin's paragraph could have meant the disturbance to
    be, best first: the position read, then -- for a position JTWC may have
    mistyped -- the hemisphere slips that stay in the area, and the
    previous position. Each is ((lat, lon), placed, typed)."""
    at = (item["lat"], item["lon"])
    # the current position as typed: only a paragraph that HAS one can
    # have mistyped it (a ring already on the previous position for want
    # of a current one has nothing to slip)
    typed = item.get("typed") or (
        [item["lat"], item["lon"]] if item.get("placed") == "current"
        else None)
    out = [(at, item.get("placed") or "current", item.get("typed"))]
    if typed is None:
        return out
    areas = fb_jtwc_stwa.home_areas(item.get("area") or "", item["invest"])
    for q in fb_jtwc_stwa.hemisphere_slips(tuple(typed)):
        if q != at and fb_jtwc_stwa.in_area(areas, q):
            out.append((q, "corrected", list(typed)))
    prev = tuple(item["prev"]) if item.get("prev") else None
    if prev and prev != at and fb_jtwc_stwa.in_area(areas, prev):
        out.append((prev, "previous", list(typed)))
    return out


def _fetch_jtwc_tcfa(url, timeout=20):
    """An invest's Formation Alert text off JTWC's server, or ""."""
    return fb_jtwc_stwa.fetch_url(url, "FORMATION ALERT", timeout=timeout)


def _tcfa_for(area, item, bulletin, text, url, now, modified=None):
    """The alert payload for one suspect area, or None if `text` is not an
    alert this map should draw for it (see the rules above).

    `modified` is the file's Last-Modified, when the server gave one. It
    dates the alert outright: the DDHHMM is read as the one nearest the day
    the file was posted, not the bulletin's, so an earlier invest's alert
    under a recycled number cannot pass for this one's by landing within
    the hour before the citation."""
    ref = bulletin["issued"] or now
    a = (fb_jtwc_stwa.parse_tcfa(text, ref=modified or ref) if text
         else None)
    if a is None or a["cancelled"] or a["shape"] not in ("line", "radius"):
        return None
    at = a["center"] or (a["point"] if a["shape"] == "radius"
                         else a["line"][0])
    if (a["invest"] and item["invest"]
            and item["invest"] not in (a.get("invests") or [a["invest"]])
            and _haversine_nm(at[0], at[1], item["lat"], item["lon"])
            > TCFA_SAME_CENTER_NM):
        return None
    issued = a["issued"]
    if issued is None:
        return None
    m = re.search(r"(\d{6})\s*$", (item["tcfa"] or {}).get("wmo", ""))
    floor = fb_jtwc_stwa._dtg_near(m.group(1), ref) if m else None
    if floor is None:
        floor = ref - timedelta(hours=TCFA_REISSUE_H)
    if not (floor - timedelta(hours=1) <= issued
            <= max(floor, ref) + timedelta(hours=TCFA_REISSUE_H)):
        return None
    if modified is not None and modified < floor - timedelta(hours=1):
        return None                   # the file predates the alert cited
    if a["expires"] and a["expires"] < now - timedelta(hours=TCFA_LAPSE_GRACE_H):
        return None
    # The alert is about THIS disturbance when its center is near where the
    # paragraph puts it. A paragraph with a hemisphere mistyped the reader
    # could not settle on its own ("14.9S 149.W" beside a previous position
    # of 14.8S 149.3E) is settled here: the alert is JTWC's second word on
    # where the system is, and the ring moves to the reading it confirms.
    near = [r for r in _item_readings(item)
            if _haversine_nm(at[0], at[1], r[0][0], r[0][1]) <= TCFA_MATCH_NM]
    if not near:
        return None
    (lat, lon), placed, typed = near[0]
    if (lat, lon) != (item["lat"], item["lon"]):
        logger.info("storm globe: %s ringed at %s, where its Formation Alert "
                    "puts it (the bulletin reads %s)", item["invest"],
                    (lat, lon), (item["lat"], item["lon"]))
        area.update(lat=lat, lon=lon, placed=placed, typed=typed or [],
                    pts=_nm_ring(lon, lat, JTWC_RING_NM))
    if a["shape"] == "line":
        ring, axis = _tcfa_box(a["line"], a["width_nm"])
    else:
        ring, axis = _nm_ring(a["point"][1], a["point"][0], a["width_nm"]), []
    return {
        "key": area["key"] + " TCFA", "area": area["key"],
        "invest": item["invest"] or "", "region": item["region"],
        "basin": item["basin"], "bulletin": area["bulletin"],
        "header": a["header"], "issued": _iso(issued),
        "expires": _iso(a["expires"]),
        "reissued": a["reissued"], "corrected": a["corrected"],
        "shape": a["shape"], "width_nm": a["width_nm"],
        "line": ([[p[1], p[0]] for p in a["line"]] if a["line"] else []),
        "point": [a["point"][1], a["point"][0]] if a["point"] else [],
        "center": [a["center"][1], a["center"][0]] if a["center"] else [],
        "motion": a["motion"] or "", "winds": a["winds"] or "",
        "window": a["window"] or "",
        "pts": ring, "axis": axis,
        "summary": a["summary"], "expiry": a["expiry"], "url": url,
    }


def jtwc_areas(timeout=20, now=None, alerts=True):
    """JTWC's suspect areas, both bulletins, as rings with their words.

    The JTWC basins' answer to genesis_areas: every disturbance ABPW10 and
    ABIO10 are still watching, where the bulletin puts it, its 24 h rating
    and whether a Formation Alert is out, and the paragraph JTWC wrote
    about it verbatim -- the page shows that on a click. Read by
    fb_jtwc_stwa, the same reader the West Pacific outlook chart uses.

    A HIGH area gets its Formation Alert too, fetched from the invest's own
    product and drawn as JTWC draws it -- the box (or, now and then, the
    circle) the alert says formation is possible within -- with its
    verbatim statement and the time it runs to. Only an alert the bulletin
    vouches for is kept: see _tcfa_for.

    `alerts` False reads the bulletins only, for a caller that wants to
    know which invests JTWC is watching and not what their alerts say.

    Returns {"areas": [...], "alerts": [...], "bulletins": {"ABPW10":
    {header, issued, valid, reissued, corrected}}}. A bulletin that did not
    come back is simply absent: an empty list and a failed fetch are told
    apart by "bulletins", which the page reads to say which it is.
    """
    now = now or datetime.now(timezone.utc)
    out = {"areas": [], "alerts": [], "bulletins": {}}
    wanted = []
    names = list(fb_jtwc_stwa.URLS)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        texts = list(pool.map(
            lambda k: _fetch_jtwc_outlook(fb_jtwc_stwa.URLS[k], timeout),
            names))
    for which, text in zip(names, texts):
        b = fb_jtwc_stwa.parse(text) if text else None
        if b is None:
            continue
        out["bulletins"][which] = {
            "header": b["header"], "issued": _iso(b["issued"]),
            "valid": [_iso(b["valid"][0]), _iso(b["valid"][1])],
            "reissued": b["reissued"], "corrected": b["corrected"],
        }
        for it in fb_jtwc_stwa.suspect_areas(b):
            area = {
                "key": f"{which} {it['para']}",
                "bulletin": which, "para": it["para"],
                "region": it["region"], "basin": it["basin"],
                "invest": it["invest"] or "", "kind": it["kind"],
                "lon": it["lon"], "lat": it["lat"],
                "placed": it["placed"] or "",
                "typed": it.get("typed") or [],
                "potential": it["potential"] or "",
                "trend": it["trend"] or "",
                "tcfa": it["tcfa"]["wmo"] if it["tcfa"] else "",
                "pts": _nm_ring(it["lon"], it["lat"], JTWC_RING_NM),
                "text": it["text"],
                "alert": "",
            }
            out["areas"].append(area)
            if alerts and it["invest"] and (it["tcfa"]
                                            or it["potential"] == "HIGH"):
                url = fb_jtwc_stwa.tcfa_url(it["invest"], b["issued"] or now)
                if url:
                    wanted.append((area, it, b, url))
    if wanted:
        urls = sorted({w[3] for w in wanted})
        with concurrent.futures.ThreadPoolExecutor(
                max_workers=min(4, len(urls))) as pool:
            texts = dict(zip(urls, pool.map(
                lambda u: _fetch_jtwc_tcfa(u, timeout), urls)))
        for area, it, b, url in wanted:
            al = _tcfa_for(area, it, b, texts.get(url, ""), url, now,
                           modified=fb_jtwc_stwa.last_modified(url))
            if al is None:
                logger.info("storm globe: no current Formation Alert drawn "
                            "for %s (%s)", it["invest"], url)
                continue
            area["alert"] = al["key"]
            out["alerts"].append(al)
    return out


# ---------------------------------------------------------------------------
# THE ENVIRONMENT UNDER IT ALL
# ---------------------------------------------------------------------------
def _mesh(lon, lat):
    """(grid_x, grid_y) for fb_meso_web.tile from 1-D axes."""
    return np.meshgrid(np.asarray(lon, dtype="float64"),
                       np.asarray(lat, dtype="float64"))


def _simplify(seg, tol):
    """Douglas-Peucker on one traced contour: drop the vertices that carry
    no shape, keep the ones that do.

    This replaced a flat `seg[::2]`, and the difference is the whole reason
    the isobars can now be traced twice as finely for the same money. A
    stride is blind -- it throws away every other vertex whether the line is
    running dead straight across an ocean or turning through a low's centre,
    so the straight run costs vertices it does not need and the turn loses
    the ones it does. Half the vertices of an isobar are on straight runs.

    `tol` is in degrees: the furthest a kept line may sit from the traced
    one. Tied to the tracing grid by the caller, so it stays sub-pixel at
    the zoom the tracing resolution is honest at.

    Falls back to the old stride if shapely is not importable — the geometry
    stack is a hard dependency everywhere this actually runs, but a coarse
    isobar is a better failure than no isobar."""
    try:
        from shapely.geometry import LineString
    except Exception:                                         # noqa: BLE001
        return seg[::2]
    try:
        out = np.asarray(LineString(seg).simplify(tol,
                                                  preserve_topology=False).coords)
    except Exception:                                         # noqa: BLE001
        return seg[::2]
    return out if len(out) >= 4 else seg


def _iso_lines(grid_x, grid_y, field, levels, step_deg=0.5, key=None,
               simplify_deg=None):
    """A field's isolines as polylines, one entry per level.

    Same tracing the height ladders and the surface isobars go through
    (fb_meso_global._height_lines / _mslp_lines): contourpy on the thinned
    grid, geometry on the wire, the browser draws it.

    TWO KNOBS, and they are not the same knob. `step_deg` is the grid the
    contour is TRACED on and decides how much shape the line can have at
    all; `simplify_deg` is how finely that shape is then described. The
    first cut spent both on the same blunt instrument -- trace coarse, then
    drop every other vertex -- which is the worst of the trade: a 1 degree
    trace cannot resolve a trough it never sampled, and a fixed stride then
    removes vertices from the bends it did resolve. Tracing finer and
    simplifying by SHAPE buys most of the detail back for the same payload
    (see _simplify).

    `simplify_deg` defaults to an eighth of the tracing step, which is the
    point where the kept line is inside the width of its own stroke at the
    zoom that tracing step is honest at.
    """
    import contourpy
    sx, sy = fb_meso_web._thin(grid_x, grid_y, step_deg)
    gx = np.asarray(grid_x)[::sy, ::sx]
    gy = np.asarray(grid_y)[::sy, ::sx]
    fv = np.asarray(field, dtype="float64")[::sy, ::sx]
    tol = float(step_deg) / 8.0 if simplify_deg is None else float(simplify_deg)
    cg = contourpy.contour_generator(gx, gy, np.ma.masked_invalid(fv))
    out = []
    for lvl in levels:
        for seg in cg.lines(float(lvl)):
            seg = np.asarray(seg)
            if seg.shape[0] < 4:
                continue
            ln = {"v": float(lvl),
                  "pts": [[round(float(a), 2), round(float(b), 2)]
                          for a, b in _simplify(seg, tol)]}
            # A KEY isoline is one the reader is always looking for, so it
            # is exempt from the viewer's zoom thinning and drawn heavier.
            # Which line that is, is meteorology, so it is decided here and
            # not in the browser.
            if key is not None and abs(float(lvl) - float(key)) < 1e-6:
                ln["key"] = True
            out.append(ln)
    return out


# ---------------------------------------------------------------------------
# THE ENVIRONMENT MENU
#
# What CIMSS's TCTrak puts beside a storm, as far as this suite can actually
# source it: the ocean under the system, the shear over it, the moisture
# around it, the spin below and the outflow above, and where the deep-layer
# flow is going to take it. One GFS subset feeds all of them.
#
# NOT here, and why: ocean heat content (RSMAS publishes no feed this app
# reaches), maximum potential intensity (Emanuel's, which needs a sounding
# stack this build does not assemble), and everything imagery-side --
# IR/WV/VIS, AMSU and ATMS channels, 85/183 GHz microwave, GLM lightning,
# ASCAT and scatterometer winds. Those are pipelines, not layers, and the
# per-storm satellite work already lives in tc_discussion's microwave and
# infrared structure reads.
#
# spec: (label, source expression, colormap, lo, hi, alpha, tick step)
# Every derivation is the ENGINE's -- weather_maps.compute_vorticity and
# compute_divergence through fb_meso_global._derive's own dispatch -- so a
# retuned chart moves this map with it.
GFS_LEVELS = (200, 500, 850)
_GFS_CACHE_TAG = "fb_stormglobe_gfs"
# The step the fills are timed on. GFS 0.25 posts hourly, but an hourly
# target would refetch fifteen megabytes every time the clock ticked over
# for a synchronization the storms themselves cannot use: advisories come
# on threes, and 1.5 hours of slack is 25 nm on a fast cyclone.
ENV_STEP_H = 3


def _gfs_cache_dir():
    """Where the GFS subset is kept between runs.

    NOT tempfile.gettempdir(). That put a 15 MB npz per six-hourly cycle on
    the root filesystem — which on this machine is the small SSD, 82% full,
    while the whole install deliberately lives on the M.2 — and, worse,
    /tmp is cleared on reboot. So the FIRST look at the tropical globe after
    every restart paid the full NOMADS fetch again, and the environment
    selections took a minute to appear that they did not need to take.

    fb_paths.CACHE_DIR is where every other NOMADS pull already goes (RTOFS,
    GFS-Wave, the topo tiles), which also means the once-per-boot cache
    sweep can see it.
    """
    try:
        import fb_paths
        d = os.path.join(fb_paths.CACHE_DIR, "storm_globe")
    except Exception:                                          # noqa: BLE001
        import tempfile
        return tempfile.gettempdir()
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        import tempfile
        return tempfile.gettempdir()
    return d


def _env_valid_at(now=None, fixes=()):
    """The hour the environment fills should be VALID at.

    THE STORMS' OWN HOUR, not the clock's. The first cut snapped the wall
    clock to the nearest three hours, which at 1353Z asks for a field valid
    1500Z -- and put a 1500Z pressure centre beside a marker on the 1200Z
    fix, three hours apart again in the other direction. A marker is never
    in the future. Whatever the fills are valid at, it has to be a time the
    storms could also be at.

    So the newest fix on the map decides, and where nothing on the map
    carries one (a JTWC-only page, or no live systems at all) the clock is
    rounded DOWN to the step. Never up.
    """
    newest = None
    for t in fixes:
        d = _iso_utc(t)
        if d is not None and (newest is None or d > newest):
            newest = d
    if newest is not None:
        return newest.replace(minute=0, second=0, microsecond=0)
    now = now or datetime.now(timezone.utc)
    step = ENV_STEP_H * 3600.0
    return datetime.fromtimestamp(
        (now.timestamp() // step) * step, timezone.utc)


def _stamp(d, cyc, fhr):
    """Tag a subset with the run it came from and the hour it is valid at."""
    d["cycle"] = cyc
    d["fhr"] = int(fhr)
    d["valid"] = cyc + timedelta(hours=int(fhr))
    return d


def _gfs_fields(timeout=180, now=None, fixes=()):
    """One global GFS subset VALID NOW, carrying every environment layer's
    input.

    NOT f000 of the newest posted cycle, which is what this first did. A
    cycle is only a candidate three and a half hours after its own hour, so
    its ANALYSIS is between 3.5 and 9.5 hours old the whole time it is the
    newest one -- and a storm map is a picture of a moving object. Seen live
    on EP122026 LOWELL, running 18 kt: the marker sat on NHC's 09Z fix at
    21.9N and the pressure field under it was the 00Z analysis, whose low
    was at 19.5N. Both were right; 150 nm apart, they read as an error, and
    a forecaster reading the environment off the wrong side of a 963 mb
    cyclone is being actively misled.

    So the forecast hour that LANDS on the map's own valid time is what gets
    asked for -- 06Z f003 at 0930Z, not 00Z f000 -- with the analyses kept
    as the backstop for the rare cycle whose later hours are not posted yet.
    A three-hour forecast of the pressure field is a far better statement of
    where the low is now than a nine-hour-old analysis of where it was.

    Deliberately NOT tropical_shear_atl.fetch_gfs_shear: that function is
    UGRD/VGRD at two levels and its cache key belongs to the shear charts,
    while this needs five variables at four levels. What IS shared is the
    interpretation -- the deep-layer shear built from these fields is binned
    on tc_diagnostics._SHEAR_BINS through that module's own colormap, so
    green here means what green means on the per-storm shear trend.

    Returns a dict of 2-D arrays plus `lon`, `lat`, `cycle`, `fhr` and
    `valid`, or None. Cached per (cycle, hour) beside the other NOMADS
    pulls; a cache hit makes the whole environment half of a rebuild free.
    """
    import requests
    now = now or datetime.now(timezone.utc)
    want = _env_valid_at(now, fixes)
    base = (now - timedelta(hours=3, minutes=30)).replace(
        minute=0, second=0, microsecond=0)
    newest = base.replace(hour=(base.hour // 6) * 6)
    lev_q = ("".join(f"&lev_{lv}_mb=on" for lv in sorted(set(GFS_LEVELS) | {700}))
             + "&lev_mean_sea_level=on"
             + "&lev_entire_atmosphere_%5C%28considered_as_a_single_layer%5C%29=on")
    var_q = ("&var_UGRD=on&var_VGRD=on&var_RH=on&var_PWAT=on&var_PRMSL=on")
    tmp = _gfs_cache_dir()
    cycles = [newest - timedelta(hours=6 * k) for k in range(5)]
    # Newest run first, each asked for the hour that lands on `want`; then
    # the same runs again at f000. The order is deliberate: an OLDER cycle
    # timed onto the map beats a newer one three hours behind it, and only
    # when no run will answer for the right hour does an analysis do.
    tries = [(c, max(0, min(120, int(round(
        (want - c).total_seconds() / 3600.0))))) for c in cycles]
    tries += [(c, 0) for c, f in tries if f]
    for cyc, fhr in tries:
        key = cyc.strftime("%Y%m%d%H")
        cache = os.path.join(tmp, f"{_GFS_CACHE_TAG}_{key}f{fhr:03d}.npz")
        if os.path.exists(cache):
            try:
                with np.load(cache) as d:
                    out = {n: d[n].copy() for n in d.files}
                logger.info("storm globe: GFS field cache hit (%s f%03d)",
                            key, fhr)
                return _stamp(out, cyc, fhr)
            except Exception:                                  # noqa: BLE001
                pass                       # unreadable cache: refetch below
        url = (tropical_shear_url()
               + f"?dir=%2Fgfs.{cyc:%Y%m%d}%2F{cyc:%H}%2Fatmos"
                 f"&file=gfs.t{cyc:%H}z.pgrb2.0p25.f{fhr:03d}"
               + var_q + lev_q + "&subregion=&leftlon=-180&rightlon=180"
                                 "&toplat=85&bottomlat=-85")
        logger.info("storm globe: GFS fields, trying %s f%03d (valid %s)",
                    key, fhr, (cyc + timedelta(hours=fhr)).strftime("%d/%HZ"))
        try:
            r = requests.get(url, headers=_HDRS, timeout=timeout,
                             allow_redirects=False)
        except Exception as e:                                 # noqa: BLE001
            logger.info("storm globe: %s request failed (%s)", key, e)
            continue
        # A redirect or an HTML body is NOMADS refusing us, not a missing
        # cycle -- the same distinction fetch_gfs_shear draws.
        if (r.status_code != 200 or len(r.content) < 5000
                or r.content[:1] == b"<"):
            logger.info("storm globe: %s f%03d unavailable "
                        "(HTTP %s, %d bytes)",
                        key, fhr, r.status_code, len(r.content))
            continue
        got = _read_gfs_grib(r.content)
        if got is None:
            continue
        _stamp(got, cyc, fhr)
        try:
            np.savez_compressed(
                cache, **{n: v for n, v in got.items()
                          if n not in ("cycle", "fhr", "valid")})
            _prune_stale_subsets(tmp, f"{_GFS_CACHE_TAG}_{key}",
                                 cache)
        except Exception:                                      # noqa: BLE001
            pass                           # a cache we cannot write is fine
        return got
    logger.warning("storm globe: no GFS cycle answered for the "
                   "environment layers")
    return None


def _prune_stale_subsets(tmp, run, keep):
    """One subset per run on disk, not one per hour asked of it.

    Each of these is fifteen megabytes and the hour we want moves through
    the cycle, so caching per (cycle, hour) without this would leave a
    fresh copy behind every three hours instead of every six. A later hour
    of the same run supersedes an earlier one outright -- nothing ever
    reaches back for it -- so it goes when the new one lands. Older RUNS
    are left alone: those are the backstop when NOMADS will not answer.

    `run` is the cache prefix that names the cycle and nothing else. Built
    by the caller rather than sliced back off the filename, because the tag
    itself starts with an "f" and a prefix parsed wrong here is a glob that
    sweeps the whole cache directory.
    """
    import glob
    if not run or _GFS_CACHE_TAG not in run:
        return
    for f in glob.glob(os.path.join(tmp, run + "f*.npz")):
        if os.path.abspath(f) == os.path.abspath(keep):
            continue
        try:
            os.unlink(f)
        except OSError:
            pass


def tropical_shear_url():
    """The NOMADS grib filter, named once so the fetch above and the shear
    products cannot drift apart on the endpoint."""
    import tropical_shear_atl as tsa
    return tsa.NOMADS_FILTER


def _read_gfs_grib(blob):
    """The subset as named arrays, or None. Each level type is opened on its
    own because cfgrib will not mix them in one dataset."""
    import tempfile
    import xarray as xr
    tf = tempfile.NamedTemporaryFile(suffix=".grib2", delete=False)
    tf.write(blob)
    tf.close()
    out, lat, lon = {}, None, None
    try:
        try:
            ds = xr.open_dataset(
                tf.name, engine="cfgrib", backend_kwargs=dict(
                    indexpath="",
                    filter_by_keys={"typeOfLevel": "isobaricInhPa"}))
        except Exception as e:                                 # noqa: BLE001
            logger.warning("storm globe: isobaric levels unreadable (%s)", e)
            return None
        lat = ds["latitude"].values.astype("float64")
        lon = ds["longitude"].values.astype("float64")
        for lv in GFS_LEVELS:
            for src, dst in (("u", "u"), ("v", "v")):
                try:
                    out[f"{dst}{lv}"] = (ds[src].sel(isobaricInhPa=lv)
                                         .values.astype("float32"))
                except Exception:                              # noqa: BLE001
                    pass
        try:
            out["rh700"] = (ds["r"].sel(isobaricInhPa=700)
                            .values.astype("float32"))
        except Exception:                                      # noqa: BLE001
            pass
        ds.close()
        for keys, name, dst in (
                ({"typeOfLevel": "meanSea"}, "prmsl", "prmsl"),
                ({"typeOfLevel": "atmosphereSingleLayer"}, "pwat", "pwat")):
            try:
                d2 = xr.open_dataset(tf.name, engine="cfgrib",
                                     backend_kwargs=dict(
                                         indexpath="", filter_by_keys=keys))
                var = name if name in d2 else list(d2.data_vars)[0]
                out[dst] = d2[var].values.astype("float32")
                d2.close()
            except Exception as e:                             # noqa: BLE001
                logger.info("storm globe: %s not in the subset (%s)", dst, e)
    finally:
        for junk in (tf.name, tf.name + ".923a8.idx"):
            try:
                os.unlink(junk)
            except OSError:
                pass
    if lat is None or not out:
        return None
    out["lat"], out["lon"] = lat, lon
    return out


def sst_tile():
    """Global SST as the suite's OWN sea-surface product paints it.

    atl_sst_currents fetches OISST v2.1 and fills it through the ga_temp
    colormap on Normalize(-73.333, 54.444) -- a colormap that spans the
    whole temperature range every FrostByte surface product uses, of which
    an ocean occupies one slice. Sampling the ramp only across THAT slice
    is what makes 28 C here the same color as 28 C on the drawn chart; a
    ramp stretched 0-34 over the full colormap would be a different map
    wearing the same palette.
    """
    import atl_sst_currents
    sst, when = atl_sst_currents.fetch_oisst([-175.0, 175.0, -75.0, 75.0])
    if sst is None:
        return None
    lon = np.asarray(sst.lon.values, dtype="float64")
    lat = np.asarray(sst.lat.values, dtype="float64")
    val = np.asarray(sst.values, dtype="float64")
    gx, gy = _mesh(lon, lat)
    lo, hi = 0.0, 34.0
    cm_lo, cm_hi = -73.333, 54.444
    from matplotlib import colormaps
    try:
        import weather_maps as wm
        cm = wm.get_ga_temp_cmap()
    except Exception:                                          # noqa: BLE001
        cm = colormaps["turbo"]
    ramp = [[int(round(c * 255)) for c in
             cm((lo + (hi - lo) * t - cm_lo) / (cm_hi - cm_lo))[:3]]
            for t in np.linspace(0.0, 1.0, 48)]
    fm = {"label": "Sea Surface Temperature (°C)", "lo": lo, "hi": hi,
          "ramp": ramp, "alpha": 0.86,
          "ticks": [float(t) for t in np.arange(0, 35, 4)]}
    t = fb_meso_web.tile(
        gx, gy, None, None, name="Ocean",
        source="OISST v2.1 daily analysis" + (f" · {when}" if when else ""),
        field=val, fmeta=fm, step_deg=0.25)
    # Isotherms every 2 degrees -- the sea-surface chart's own interval
    # ("Evan's pick over 4 C -- the dense mesoscale detail is wanted", see
    # atl_sst_currents). The fill says roughly how warm; the lines are what
    # you actually read a gradient, an eddy or a cold wake off.
    # 26 C is marked as the key line. It is the canonical tropical-cyclone
    # threshold -- the depth-integrated heat matters more than the skin
    # temperature, but 26 is the line every forecaster looks for first, and
    # on a map whose whole subject is cyclones it should not be one of
    # seventeen identical dashes that the zoom thinning may drop.
    t["iso"] = _iso_lines(gx, gy, val, np.arange(0.0, 34.1, 2.0), key=26.0)
    t["iso_unit"] = "°C"
    t["iso_step"] = 2.0
    t["iso_label"] = "Isotherms"
    t["layer"] = "sst"
    t["layer_label"] = "SST"
    return t


# The ocean layers that are not the sea-surface temperature itself. They ride
# the same modules the drawn basin charts do (fb_oisst, ocean_heat, fb_gfsbox),
# so the globe and the chart cannot disagree about what today's anomaly is:
# same analysis, same normals, same integral, same palette.
#
# Each is its own fetch and its own guard. The SST-anomaly slice is the OISST
# read the SST layer already made plus one normals read; dust is one small
# grib subset; the heat potential is the expensive one -- a 3-D ocean read --
# and it is cached for twelve hours per analysis, which is how often the
# analysis moves.
_GLOBE_OCEAN_EXTENT = (-175.0, 175.0, -75.0, 75.0)
_GLOBE_HEAT_EXTENT = (-180.0, 180.0, -50.0, 50.0)
_GLOBE_DUST_EXTENT = (-180.0, 180.0, -60.0, 60.0)


def _ramp_from(cm, n=48):
    """A colormap as the viewer's ramp: n RGB stops it interpolates between."""
    return [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, n)]


def ssta_tile():
    """Global SST anomaly — the departure the Tropical tab's chart draws.

    Same arithmetic as sst_anomaly.py: today's OISST analysis minus the
    1991-2020 daily normal for that calendar day, NOT PSL's published
    1971-2000 anomaly. On the globe the difference is a few tenths of a
    degree everywhere at once, which is exactly the sort of offset that would
    make the sphere and the chart quietly disagree.
    """
    import fb_oisst
    import fb_tropchart
    anom, _sst, when = fb_oisst.anomaly(_GLOBE_OCEAN_EXTENT, "globe")
    if anom is None:
        return None
    lon = np.asarray(anom.lon.values, dtype="float64")
    lat = np.asarray(anom.lat.values, dtype="float64")
    val = np.asarray(anom.values, dtype="float64")
    gx, gy = _mesh(lon, lat)
    lo, hi = -4.0, 4.0
    fm = {"label": "SST Anomaly (°C vs. 1991–2020)", "lo": lo, "hi": hi,
          "ramp": _ramp_from(fb_tropchart.diverging_cmap()), "alpha": 0.86,
          "ticks": [float(t) for t in np.arange(-4, 4.1, 1)]}
    t = fb_meso_web.tile(
        gx, gy, None, None, name="Ocean anomaly",
        source="OISST v2.1 minus the 1991–2020 daily normal"
               + (f" · {when}" if when else ""),
        field=val, fmeta=fm, step_deg=0.25)
    # Zero is the line that matters on a departure field, so it is the key
    # one: everything warmer than the date says it should be is on one side
    # of it.
    # Traced on a 1-degree grid at 2-degree intervals, not the half-degree
    # ladder the SST layer uses: an anomaly field is intrinsically wigglier
    # than the temperature it comes from, and the finer trace tripled this
    # layer's share of the wire for shape nobody reads off a sphere.
    t["iso"] = _iso_lines(gx, gy, val, np.arange(-4.0, 4.1, 2.0), key=0.0,
                          step_deg=1.0)
    t["iso_unit"] = "°C"
    t["iso_step"] = 2.0
    t["iso_label"] = "Anomaly lines"
    t["layer"] = "ssta"
    t["layer_label"] = "SST anom"
    return t


def ocean_heat_tile():
    """Global tropical-belt ocean heat potential and the 26 °C isotherm depth.

    50S-50N rather than pole to pole: TCHP is defined against the 26 °C
    isotherm, so outside that belt it is zero by construction, and reading a
    3-D ocean analysis to paint a band of zeros over the Southern Ocean would
    double the slowest fetch on the globe for nothing. 50 rather than 45
    because the Atlantic's own chart reaches 50N, and the Gulf Stream's warm
    eddies do not stop at the tropics.
    """
    import ocean_heat
    box = ocean_heat.fetch(_GLOBE_HEAT_EXTENT, "globe", stride=8)
    lon = np.asarray(box["lon"], dtype="float64")
    lat = np.asarray(box["lat"], dtype="float64")
    val = np.asarray(box["tchp"], dtype="float64")
    gx, gy = _mesh(lon, lat)
    lo, hi = 0.0, 160.0
    fm = {"label": "Ocean Heat Potential (kJ cm⁻²)", "lo": lo, "hi": hi,
          "ramp": _ramp_from(ocean_heat._tchp_cmap()), "alpha": 0.86,
          "ticks": [float(t) for t in np.arange(0, 161, 20)]}
    t = fb_meso_web.tile(
        gx, gy, None, None, name="Ocean heat",
        source=f"US Navy ESPC-D-V02 · {box['analysis']}Z",
        field=val, fmeta=fm, step_deg=0.5)
    # 100 is the key line: above it the ocean is not what limits the storm.
    t["iso"] = _iso_lines(gx, gy, val, np.arange(20.0, 161.0, 20.0), key=100.0)
    t["iso_unit"] = "kJ cm⁻²"
    t["iso_step"] = 20.0
    t["iso_label"] = "Heat lines"
    t["layer"] = "ohc"
    t["layer_label"] = "Ocean heat"
    return t


def dust_tile():
    """Global dust optical depth — the Saharan Air Layer, and every other
    dust plume the season has (the Arabian Sea's, Australia's).

    GEFS-Aerosols, addressed by GRIB constituent: every aerosol record in the
    file decodes as shortName 'unknown', and dust is told from sea salt and
    sulfate only by constituentType 62001.
    """
    import fb_gfsbox as gb
    import tropical_env
    box = gb.fetch(_GLOBE_DUST_EXTENT, [gb.aerosol("dust")], "globe_dust",
                   source=gb.GEFS_CHEM)
    if box is None:
        return None
    lon = np.asarray(box["lon"], dtype="float64")
    lat = np.asarray(box["lat"], dtype="float64")
    val = np.asarray(box["dust"], dtype="float64")
    # Clean air is left UNPAINTED rather than filled with the palette's
    # palest stop: at lo = 0 the whole planet came out cream, because most of
    # it has an optical depth of about 0.02. 0.05 is where the drawn chart
    # starts its fill too.
    val = np.where(val < 0.05, np.nan, val)
    gx, gy = _mesh(lon, lat)
    lo, hi = 0.05, 1.5
    fm = {"label": "Dust Optical Depth (550 nm)", "lo": lo, "hi": hi,
          "ramp": _ramp_from(tropical_env._dust_cmap()), "alpha": 0.82,
          "ticks": [0.05, 0.25, 0.5, 0.75, 1.0, 1.25, 1.5]}
    t = fb_meso_web.tile(
        gx, gy, None, None, name="Dust",
        source=f"GEFS-Aerosols {box['cycle']:%Y-%m-%d %HZ} analysis",
        field=val, fmeta=fm, step_deg=0.25)
    # 0.3 is where the haze becomes a suppressed environment rather than a
    # dirty sky.
    t["iso"] = _iso_lines(gx, gy, val, [0.1, 0.3, 0.5, 0.8, 1.1], key=0.3)
    t["iso_unit"] = ""
    t["iso_step"] = 0.2
    t["iso_label"] = "Dust lines"
    t["layer"] = "dust"
    t["layer_label"] = "Dust"
    return t


def _cmap_ramp(name, n=32):
    from matplotlib import colormaps
    cm = colormaps[name]
    return [[int(round(c * 255)) for c in cm(t)[:3]]
            for t in np.linspace(0.0, 1.0, n)]


def _shear_ramp():
    """The favorability ladder, sampled so its band edges survive the
    viewer's linear interpolation: the chart bands this through a
    BoundaryNorm, and 128 stops put every band edge within a third of a
    knot of where the chart draws it."""
    import tropical_shear_atl as tsa
    _cm, _n, bounds, _lab, colors = tsa._favorability_cmap()
    lo, hi = float(bounds[0]), float(bounds[-1])
    ramp = []
    for t in np.linspace(0.0, 1.0, 128):
        v = lo + (hi - lo) * t
        idx = max(0, min(len(colors) - 1,
                         int(np.searchsorted(bounds, v, side="right")) - 1))
        h = colors[idx].lstrip("#")
        ramp.append([int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)])
    return ramp, lo, hi, [float(b) for b in bounds]


# The ocean layers that follow SST on the rack, in the order they are read.
# Their builders are one-offs rather than a table like ENV_SPECS, because
# each one is a different dataset — a daily analysis, a 3-D ocean model and
# an aerosol forecast — and there is nothing shared to drive from a table.
OCEAN_LAYER_LABELS = {"ssta": "SST anomaly", "ohc": "ocean heat potential",
                      "dust": "dust"}

# What the rack offers, in the order it offers it. Each entry says how to
# get its field out of one GFS subset and how the charts paint it.
ENV_SPECS = [
    ("shear", "Shear", "200–850 mb Shear (kt)"),
    ("midshear", "Mid shear", "500–850 mb Shear (kt)"),
    ("steer", "Steering", "850–200 mb Mean Flow (kt)"),
    ("tpw", "TPW", "Precipitable Water (in)"),
    ("dryair", "Dry air", "700 mb Relative Humidity (%)"),
    ("vort850", "Vorticity", "850 mb Rel. Vorticity (10⁻⁵ s⁻¹)"),
    ("divg200", "Outflow", "200 mb Divergence (10⁻⁵ s⁻¹)"),
    ("mslp", "MSLP", "Mean Sea Level Pressure (mb)"),
]


def _gfs_env_tile(key, label, g, centers=()):
    """One environment layer off the shared GFS subset, or None.

    Table-driven because these are eight readings of one download, and eight
    near-identical builders is eight places for a ladder to drift.
    """
    import fb_meso_global as fg
    lon = np.asarray(g["lon"], dtype="float64")
    lat = np.asarray(g["lat"], dtype="float64")

    def have(*names):
        return all(n in g for n in names)

    kt = 1.943844
    fld = ramp = ticks = None
    lo = hi = None
    alpha = 0.82
    unit_note = ""
    # THE VECTOR that belongs to the layer, drawn as the viewer's barbs:
    # (u, v in m/s, what it is, may it animate). A shear vector is not moving
    # air, so it never feeds the Animated-wind motes; the steering flow and
    # the level winds do. None = a scalar layer, fill only.
    vec = None

    if key in ("shear", "midshear"):
        top, bot = (200, 850) if key == "shear" else (500, 850)
        if not have(f"u{top}", f"v{top}", f"u{bot}", f"v{bot}"):
            return None
        du, dv = g[f"u{top}"] - g[f"u{bot}"], g[f"v{top}"] - g[f"v{bot}"]
        if centers:
            # A storm's own circulation is not the shear on it: inside
            # 500 km of each live system the field is its 180-420 nmi ring
            # mean, the number SHIPS / CIMSS / the shear trend quote
            # (fb_tc_vortex). Raw, a 135 kt Polo read 46 kt northerly at the
            # eye against SHIPS' 8 kt easterly.
            import fb_tc_vortex
            du, dv, _found = fb_tc_vortex.remove(
                lon, lat, du, dv, centers, g.get("u850"), g.get("v850"))
        fld = np.hypot(du, dv) * kt
        vec = (du, dv, f"{top}–{bot} mb shear (kt)", False)
        ramp, lo, hi, ticks = _shear_ramp()
        alpha = 0.80
    elif key == "steer":
        # The deep-layer mean flow — what actually carries a cyclone.
        # Mass-weighted over the three levels the subset carries, which is
        # the standard 850/500/200 stack the steering discussion cites.
        if not have("u200", "u500", "u850"):
            return None
        wts = {850: 0.4, 500: 0.35, 200: 0.25}
        um = sum(g[f"u{lv}"] * w for lv, w in wts.items())
        vm = sum(g[f"v{lv}"] * w for lv, w in wts.items())
        fld = np.hypot(um, vm) * kt
        vec = (um, vm, "850–200 mb mean flow (kt)", True)
        ramp, lo, hi = _cmap_ramp("cool"), 0.0, 50.0
        ticks = list(np.arange(0, 51, 5.0))
    elif key == "tpw":
        if not have("pwat"):
            return None
        import weather_maps as wm
        fld = np.asarray(g["pwat"], dtype="float64") / 25.4      # mm -> in
        ramp = [[int(round(c * 255)) for c in wm.get_pwat_cmap()(t)[:3]]
                for t in np.linspace(0.0, 1.0, 48)]
        lo, hi = 0.0, 3.0
        ticks = list(np.arange(0, 3.01, 0.25))
    elif key == "dryair":
        if not have("rh700"):
            return None
        fld = np.asarray(g["rh700"], dtype="float64")
        ramp, lo, hi = _cmap_ramp("BuGn"), 0.0, 100.0
        ticks = list(np.arange(0, 101, 10.0))
    elif key in ("vort850", "divg200"):
        lv = 850 if key == "vort850" else 200
        if not have(f"u{lv}", f"v{lv}"):
            return None
        gx, gy = _mesh(lon, lat)
        # The ENGINE's derivation, through fb_meso_global's own dispatch --
        # the same call generate_upper_air_map makes.
        fld = fg._derive("vorticity" if key == "vort850" else "divergence",
                         lv * 100, gx, gy, g[f"u{lv}"], g[f"v{lv}"],
                         None, None)
        # No rescaling. Both engine functions already return 10^-5 s^-1
        # (compute_vorticity and compute_divergence each end `* 1e5`), and
        # the first cut here guessed the units from the data's magnitude --
        # a heuristic that silently multiplies a physical field by 100000
        # when it guesses wrong is worse than no guard at all.
        fld = np.asarray(fld, dtype="float64")
        # ...under the level's own wind: the gyre's inflow at 850, the
        # outflow channel's direction at 200.
        vec = (g[f"u{lv}"], g[f"v{lv}"], f"{lv} mb wind (kt)", True)
        # The charts' OWN ladders, not new ones: vort500 runs -20..20 and
        # divcon300 -15..15 in fb_meso_global.UA_PRODUCTS. A tropical map
        # saturating on a cyclone's own core is expected -- the core wears
        # a glyph; these layers are for finding the gyre it is embedded in
        # and the outflow channel above it.
        ramp = _cmap_ramp("seismic" if key == "vort850" else "RdBu_r")
        lo, hi = (-20.0, 20.0) if key == "vort850" else (-15.0, 15.0)
        ticks = list(np.arange(lo, hi + 0.01, (hi - lo) / 6.0))
        if key == "divg200":
            unit_note = "  (red = outflow)"
    elif key == "mslp":
        if not have("prmsl"):
            return None
        fld = np.asarray(g["prmsl"], dtype="float64") / 100.0    # Pa -> mb
        ramp, lo, hi = _cmap_ramp("RdYlBu"), 960.0, 1040.0
        ticks = list(np.arange(960, 1041, 10.0))
    if fld is None:
        return None

    gx, gy = _mesh(lon, lat)
    fm = {"label": label + unit_note, "lo": float(lo), "hi": float(hi),
          "ramp": ramp, "alpha": alpha,
          "ticks": [float(t) for t in (ticks or [])]}
    cyc = g.get("cycle")
    # WHICH GFS, AND WHEN IT IS FOR. Both, because they are different
    # questions once the layer stopped always being an analysis: "08 Sep 06Z
    # f003" says which run made it and "valid 08 Sep 09Z" says the hour it
    # describes -- the hour the storms on top of it are at.
    src = "GFS 0.25°"
    if cyc is not None:
        src += cyc.strftime(" %d %b %HZ") + " f%03d" % int(g.get("fhr") or 0)
    val = g.get("valid")
    if val is not None:
        src += val.strftime(" · valid %d %b %HZ")
    t = fb_meso_web.tile(
        gx, gy, vec[0] if vec else None, vec[1] if vec else None,
        name="Environment", source=src,
        field=fld, fmeta=fm, step_deg=0.5)
    if vec:
        t["barbs"] = vec[2]
        if not vec[3]:
            t["flow"] = False
    # MSLP gets the charts' isobar ladder as lines on top of its own fill —
    # a pressure field is read off the contours, not off the colour.
    if key == "mslp":
        # The charts' own 4 mb isobar ladder (draw_isobars, and the surface
        # globe's SFC_ISOBAR_LADDER runs the same interval). 1012 and not
        # 1013.25: the standard-atmosphere value is not ON a ladder that
        # steps 940, 944, 948 ... so flagging it marked a contour that is
        # never traced, and the reference line silently never drew.
        isobars = np.arange(940.0, 1061.0, 4.0)
        # TRACED AT 0.5 deg, not 1. GFS ships this field at 0.25 and a 1 deg
        # trace threw three quarters of it away before the contour generator
        # ever saw it -- visibly polygonal the moment you scrolled into the
        # flat sector view, and a trough narrower than a degree simply did
        # not exist. Halving the step roughly doubles the isobar payload on
        # its own; _simplify gives that back by dropping the vertices on the
        # straight runs instead of every other one everywhere, so the whole
        # change lands at about twice the bytes for 1.7x the contours and
        # every bend the field actually has.
        t["iso"] = _iso_lines(gx, gy, fld, isobars, step_deg=0.5, key=1012.0,
                              simplify_deg=0.03)
        t["iso_unit"] = ""
        t["iso_step"] = 4.0
    t["layer"] = key
    return t


def env_tiles(which=None, progress=None, fixes=(), centers=()):
    """Every environment layer the rack can offer, each guarded on its own.

    `fixes` is the hour each drawn system was last fixed at, so the fills
    can be built for the time the storms are at rather than for the time
    the build happens to run (see _env_valid_at).

    Separate from build_payload because they are the SLOW half: the storm
    layers are a handful of small text fetches and land in seconds, while
    an OPeNDAP slice and a global grib subset are tens of seconds each. The
    launcher puts the storms on screen first and folds these in after, so
    the globe is never a spinner.

    ONE grib subset feeds all eight GFS layers, so offering eight readings
    of the atmosphere costs one download rather than eight.
    """
    def say(msg):
        logger.info("storm globe: %s", msg)
        if progress:
            progress(msg)

    out = []
    want = set(which) if which else None
    if want is None or "sst" in want:
        say("building the SST field")
        try:
            t = sst_tile()
            if t is not None:
                # The rack reads in a DECLARED order -- ocean, then what the
                # air is doing to it -- and not in the order the tiles
                # happen to sort. Tiles are ordered by AREA for painting,
                # which put SST at the bottom of the menu purely because
                # OISST stops at 80 degrees and the GFS subset reaches 85.
                t["layer_rank"] = 0
                out.append(t)
        except Exception as e:                                 # noqa: BLE001
            logger.warning("storm globe: SST unavailable (%s: %s)",
                           type(e).__name__, e)
    # The rest of the ocean: the departure from normal, how deep the warm
    # water goes, and what is blowing over it. Each on its own guard and its
    # own rank, in the order a forecaster reads them — how warm, how far from
    # normal, how deep, what is in the air above.
    for key, builder in (("ssta", ssta_tile), ("ohc", ocean_heat_tile),
                         ("dust", dust_tile)):
        if want is not None and key not in want:
            continue
        say(f"building the {OCEAN_LAYER_LABELS[key]} field")
        try:
            t = builder()
        except Exception as e:                                 # noqa: BLE001
            logger.warning("storm globe: %s unavailable (%s: %s)",
                           key, type(e).__name__, e)
            continue
        if t is not None:
            t["layer_rank"] = 1 + list(OCEAN_LAYER_LABELS).index(key)
            out.append(t)

    specs = [sp for sp in ENV_SPECS if want is None or sp[0] in want]
    if specs:
        say("fetching the GFS environment fields")
        try:
            g = _gfs_fields(fixes=fixes)
        except Exception as e:                                 # noqa: BLE001
            logger.warning("storm globe: GFS subset failed (%s: %s)",
                           type(e).__name__, e)
            g = None
        if g:
            for key, chip, label in specs:
                try:
                    t = _gfs_env_tile(key, label, g, centers=centers)
                except Exception as e:                         # noqa: BLE001
                    logger.warning("storm globe: %s layer failed (%s: %s)",
                                   key, type(e).__name__, e)
                    continue
                if t is None:
                    logger.info("storm globe: %s has no field in this "
                                "subset", key)
                    continue
                t["layer_label"] = chip
                t["layer_rank"] = (1 + len(OCEAN_LAYER_LABELS)
                                   + [sp[0] for sp in ENV_SPECS].index(key))
                # What the contour switch is CALLED on this layer: an
                # isotherm on the ocean, an isobar on the pressure field.
                t["iso_label"] = ("Isobars" if key == "mslp" else "Contours")
                out.append(t)
            say(f"{len(out)} environment layer(s) ready")
    return out


def _centers(systems):
    """(lat, lon) of every drawn system, for the shear layers' vortex
    removal. The field may be a few hours off the fix; fb_tc_vortex
    re-centers on the model's own vortex within 250 km."""
    out = []
    for s in (systems or []):
        try:
            la, lo = float(s.get("lat")), float(s.get("lon"))
        except (TypeError, ValueError):
            continue
        if np.isfinite(la) and np.isfinite(lo):
            out.append((la, lo))
    return out


def _fix_hours(systems):
    """Every drawn system's fix time, for the fills to be built against."""
    return [s.get("fix_t") for s in (systems or []) if s.get("fix_t")]


def build_payload(env=True, decks=True, progress=None):
    """The whole storm globe as one wire payload.

    `decks` off gives the fast pass: markers and genesis areas only, which
    is everything you need to SEE what is alive while the track fetches are
    still running. `env` off skips the two field builds -- the launcher
    passes False and folds them in with add_env once the page is up.
    """
    def say(msg):
        logger.info("storm globe: %s", msg)
        if progress:
            progress(msg)

    say("asking who is alive")
    systems = active_systems()

    say("fetching the genesis outlooks")
    # NHC's and JTWC's are two hosts and two small fetches; neither waits
    # for the other. Read before the tracks, because they are also what says
    # which invests anyone is still watching.
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        f_gtwo = pool.submit(genesis_areas)
        f_jtwc = pool.submit(jtwc_areas)
        gtwo, jtwc = f_gtwo.result(), f_jtwc.result()
    systems = drop_unnamed_invests(systems, gtwo=gtwo, jtwc=jtwc)
    say(f"{len(systems)} live system(s)")

    if decks and systems:
        say("fetching tracks, forecasts and guidance")
        # One thread per storm, capped: each storm is two or three
        # independent HTTP fetches against different hosts, so this is
        # latency-bound and the wall clock is one storm's worth, not ten.
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(storm_layers, systems))

    tiles = env_tiles(progress=progress, fixes=_fix_hours(systems),
                      centers=_centers(systems)) \
        if env else []

    named = [s for s in systems if not s["invest"]]
    meta = {
        "title": "Tropical Systems — Worldwide",
        "source": ("NHC advisories · NRL/JTWC worldwide feed · "
                   "ATCF best track + guidance · NHC & JTWC outlooks"),
        "valid": datetime.now(timezone.utc).strftime("%d %b %Y %H%MZ"),
        # A storm map is mostly bare ocean, and bare ocean is the ANSWER
        # here, not a gap in an analysis. The mesoanalysis globe's rule --
        # ground with no tile stays background, so an un-built region reads
        # as absent -- is exactly wrong for this payload, so it is switched.
        "bare_relief": True,
        # What the picker is for: the viewer sends this id back when a storm
        # is clicked, and the launcher aims its rows at it.
        "pick": True,
        "counts": {"storms": len(named),
                   "invests": len(systems) - len(named),
                   "areas": len(gtwo["areas"]),
                   "jtwc": len(jtwc["areas"]),
                   "tcfa": len(jtwc.get("alerts") or [])},
    }
    try:
        import fb_meso_global
        meta = fb_meso_global._relief_meta(meta)
    except Exception as e:                                     # noqa: BLE001
        logger.info("storm globe: terrain base unavailable (%s)", e)

    return fb_web_assets.clean({
        "meta": meta,
        "theme": fb_meso_web.theme(),
        "tiles": sorted(tiles, key=lambda t: -t["area"]),
        "storms": systems,
        "gtwo": gtwo,
        "jtwc": jtwc,
    })


def add_env(payload, progress=None):
    """Fold the environment fills into an ALREADY BUILT payload, in place.

    The storm half of a payload costs a few seconds and the fields cost a
    minute; rebuilding the first to get the second would double every fetch
    and, worse, could move the storms between the page the user is looking
    at and the one that replaces it.
    """
    tiles = (list(payload.get("tiles") or [])
             + env_tiles(progress=progress,
                         fixes=_fix_hours(payload.get("storms")),
                         centers=_centers(payload.get("storms"))))
    payload["tiles"] = sorted(tiles, key=lambda t: -t["area"])
    return payload


def write_payload(payload, out_dir, basename="storm_globe"):
    """Bake `payload` into `<out_dir>/<basename>.html`; returns the path."""
    os.makedirs(out_dir, exist_ok=True)
    return fb_meso_web.write_viewer(
        payload, os.path.join(out_dir, basename + ".html"))


def emit(out_dir, basename="storm_globe", **kw):
    """Write `<out_dir>/<basename>.html` and return the path."""
    return write_payload(build_payload(**kw), out_dir, basename)


if __name__ == "__main__":
    # The launcher's entry point: a SUBPROCESS build, so the fetches and
    # the grib decode never contend with the GUI's engine or its event loop.
    #
    #   python fb_storm_globe.py <out_dir> [--no-env] [--quick]
    #
    # The default run prints the path TWICE: once as soon as the storms are
    # on the page (seconds), and again with the environment fills baked in.
    # The launcher opens the first and swaps the payload into the live page
    # when the second lands, so the globe is up while the fields are still
    # downloading. The storm half is built ONCE and reused for both writes.
    import sys as _sys
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    _out = _sys.argv[1]
    _args = _sys.argv[2:]
    _pay = build_payload(env=False, decks="--quick" not in _args)
    print("GLOBE_READY " + write_payload(_pay, _out), flush=True)
    if "--no-env" not in _args:
        print("GLOBE_FULL " + write_payload(add_env(_pay), _out), flush=True)
