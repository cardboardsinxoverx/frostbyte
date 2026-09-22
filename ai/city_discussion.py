"""FrostByte — City Forecast Discussion (AFD-style write-up + X post pack).

Companion to the city 7-day posters. The poster shows WHAT the forecast is; this
writes the reasoning a broadcaster would say over it — the pattern, the timing,
what actually matters this week — and packages it three ways:

  * an AFD-style discussion card (the long-form write-up, poster-adjacent)
  * a short card sized to post as image 2 next to the 7-day graphic
  * an X text pack: a lead post, a numbered thread, and alt-text for the poster

THE CARDS ARE LAID OUT, NOT TYPESET. Both are "FrostByte Glass" documents built
on fb_glass_card: a chip'd header, a headline with one phrase in accent, then —
on the long card — prose down the left and an evidence rail down the right
holding the active alert, the storm-ingredients stat grid, the hazards list and
per-period confidence meters. That shape is why the model returns STRUCTURED
sections rather than six paragraphs (see _SCHEMA): hazards are an icon list,
confidence is a pair of meters, and the short card's three topic tiles are
titled by topic, not "Point 1".

The layout also enforces what the prompt asks for. An active alert is printed by
the banner and nowhere else, restatements of the alert name are stripped, a
hazard that merely repeats the banner is dropped, and every Z time is shown with
its local equivalent. The old card said one advisory four times, because nothing
stopped it.

REQUIRES AN AI ENGINE — either the bundled local model or an Anthropic API key
(see fb_llm; a keyless install uses the local one). No template fallback — the
value here is the prose.

TWO WAYS IN, and the first is the one that matters:

  1. FROM THE POSTER RUN (preferred). `state_maps/7dayrome.py --discussion`
     hands over the EXACT data it just rendered. This is the whole point: NWS
     reissues every few hours, so a discussion that re-fetches can quietly
     contradict the graphic sitting next to it on the timeline. Same numbers,
     same run, no drift.

  2. STANDALONE. `python3 city_discussion.py --city rome` imports the poster
     engine and calls its own fetchers, so the data path is still shared code —
     but it is a NEW fetch, and if a poster was made minutes earlier the two can
     disagree. Use it to write a discussion without regenerating the poster.

OUTPUT — one run writes, off one stem in the output directory:
  <city>_discussion_full_<stamp>.png   the long-form card
  <city>_discussion_short_<stamp>.png  the short card, sized to post
  <city>_x_pack_<stamp>.txt            the copy-paste post pack
  <city>_discussion_<stamp>.txt        the discussion as editable text
  <city>_draft_<stamp>.json            {payload, discussion} — kept for re-renders

EDITING: the cards are PNGs, so the text file is how you change a word without
another model run. Edit <city>_discussion_<stamp>.txt, then `--from-text` on it
re-renders both cards, the pack and the draft from your prose, and stamps them
EDITED BY HUMAN. It reads the sibling <city>_draft_<stamp>.json for the forecast
the cards are built from, so keep the two together (or pass --bundle). Same file
format and same round trip as tc_discussion — one thing to learn, not two.

USAGE:
  python3 city_discussion.py --city rome [--card full|short|both] [--model ID]
  python3 city_discussion.py --city rome --json     # inputs only, no API call
  python3 city_discussion.py --from-text <city>_discussion_<stamp>.txt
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
import re
import sys
import json
import time as _time
import logging
import argparse
import textwrap
import importlib
from datetime import datetime, timedelta, timezone

import requests
import matplotlib
matplotlib.use('Agg')

import fb_glass_card as G      # the "FrostByte Glass" card primitives
# Run narration — see fb_progress. Every step()/note() below lands in the GUI
# job card's terminal whether this runs as a subprocess, inside the poster's
# --discussion hook, or in-process under the review loop.
import fb_progress as P

_UA = "FrostByte-CityDiscussion/1.0 (frostbyte weather app)"

log = logging.getLogger("city_discussion")
try:
    import fb_paths
    OUTPUT_DIR = fb_paths.OUTPUT_DIR
except Exception:
    OUTPUT_DIR = "output"
try:
    import fb_ai
except Exception:
    fb_ai = None
try:
    import fb_llm
except Exception:
    fb_llm = None

# X's per-post limit on the free tier. The thread is built to this even though
# premium allows more, because a post that fits everywhere is worth more than
# one that needs an account tier to render.
X_POST_CHARS = 280
X_ALT_CHARS = 1000

# The long-form card's sections, in render order.
#
# HALF OF THESE ARE NO LONGER PROSE. `hazards`, `key_points` and `confidence`
# come back as structured objects, because the card renders them as components —
# an icon list, three topic tiles, a pair of meters — and prose cannot be laid
# out that way without the renderer parsing English back into fields. The list
# stays [(key, label)] because the GUI's review dialog walks it to build the
# reviewable text; that helper formats non-string values on its own.
SECTIONS = [
    ("headline", "Headline"),
    ("synopsis", "Pattern Synopsis"),
    ("near_term", "Today and Tonight"),
    ("extended", "Days 2-7"),
    ("key_points", "Key Points"),
    ("hazards", "Hazards and Impacts"),
    ("confidence", "Forecast Confidence"),
    ("alert_detail", "Active Alert"),
]

# Sections that are genuinely paragraphs. Everything else in SECTIONS is
# structured and gets its own renderer.
PROSE_SECTIONS = ("headline", "synopsis", "near_term", "extended", "alert_detail")

# Which forecast days each period-by-period section OWNS, as `seven_day`
# indices. The two must partition all seven days: `extended` used to start at
# day 3 while `near_term` covered only today and tonight, which left day 2 —
# tomorrow — belonging to neither, and the writer put it in whichever paragraph
# it felt like. The convective gate is applied over these same spans, so a
# change here moves the gate with it.
SECTION_SPANS = (("near_term", {0}), ("extended", set(range(1, 7))))

# NOTE — "Storm Ingredients" is NOT in SECTIONS, and that is deliberate. It is
# rendered by `format_ingredients()` / `ingredient_tiles()` straight from the
# derived assessment, and the model never touches it. See format_ingredients()
# for what happened when it did.


# ===========================================================================
# CONVECTIVE / MECHANISM CONTEXT
# ===========================================================================
# WHY THIS EXISTS. The first version of this product fed the model nothing but
# the NWS gridded periods, which describe CONDITIONS ("scattered showers and
# storms, 49 percent") and never MECHANISMS. Asked to mention a severe threat it
# correctly refused — "no severe weather is indicated in this data" — on a day
# when HRRR carried 3400 J/kg of CAPE under 40+ kt of deep-layer shear and the
# local office was explicitly discussing an MCS. The model was honest; the
# payload was blind. These three feeds are the fix, and they are the difference
# between a forecast summary and a forecast discussion.
_NWS_API = "https://api.weather.gov"
_SPC_RANK = {'TSTM': 0, 'MRGL': 1, 'SLGT': 2, 'ENH': 3, 'MOD': 4, 'HIGH': 5}
_SPC_NAMES = {'TSTM': 'General Thunderstorms', 'MRGL': 'Marginal (1/5)',
              'SLGT': 'Slight (2/5)', 'ENH': 'Enhanced (3/5)',
              'MOD': 'Moderate (4/5)', 'HIGH': 'High (5/5)'}


def _json(url, timeout=20):
    r = requests.get(url, headers={"User-Agent": _UA}, timeout=timeout)
    r.raise_for_status()
    return r.json()


def fetch_afd(lat, lon, timeout=20):
    """The local WFO's Area Forecast Discussion — the forecaster's own reasoning.

    This is the single most valuable input here and the one that would have
    caught the miss above: the office writes about the MCS, the NW flow regime
    and where the models disagree, none of which survives into the gridded
    periods. Returned as text for the model to reason WITH, not to copy."""
    try:
        pt = _json(f"{_NWS_API}/points/{lat},{lon}", timeout)["properties"]
        cwa = pt.get("cwa") or pt.get("gridId")
        items = _json(f"{_NWS_API}/products/types/AFD/locations/{cwa}",
                      timeout).get("@graph", [])
        if not items:
            return None
        prod = _json(items[0]["@id"], timeout)
        issued = prod.get("issuanceTime", "")
        out = {"office": cwa, "issued": issued,
               "text": (prod.get("productText") or "").strip()[:6000]}
        # AGE IT. Routine AFDs go out about twice a day, so this is the
        # SLOWEST feed in the payload while the gridded periods and the SPC
        # outlook beside it are hours fresher. A 13-hour-old discussion
        # planning for "this evening's convection" is describing weather that
        # has already happened, and the model has no way to know that from the
        # prose alone — the text reads present-tense either way.
        try:
            t = datetime.fromisoformat(issued)
            age = (datetime.now(t.tzinfo) - t).total_seconds() / 3600.0
            out["age_hours"] = round(age, 1)
            out["currency"] = (
                f"Issued {age:.1f} h ago — current."
                if age < 6 else
                f"Issued {age:.1f} h ago. Its timing words — tonight, this "
                f"afternoon, later today — are anchored to THAT issuance, not "
                f"to now, so re-anchor anything you carry across against the "
                f"gridded periods and say when the office wrote it. Where it "
                f"disagrees with a newer feed, the newer feed is newer.")
        except Exception:                             # noqa: BLE001
            pass
        return out
    except Exception as e:                            # noqa: BLE001
        log.info("AFD unavailable (%s: %s)", type(e).__name__, e)
        return None


def _point_in_feature(feat, lat, lon):
    # CITIES stores lat/lon as STRINGS. Passing those straight to
    # contains_point() raises inside the ring loop, gets swallowed by the
    # per-ring except, and every polygon test comes back False — i.e. "no SPC
    # risk anywhere", silently, on a day with a Marginal. Coerce first.
    from matplotlib.path import Path
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return False
    geom = feat.get('geometry') or {}
    polys = geom.get('coordinates') or []
    if geom.get('type') == 'Polygon':
        polys = [polys]
    for poly in polys:
        for ring in poly:
            try:
                if Path([(p[0], p[1]) for p in ring]).contains_point((lon, lat)):
                    return True
            except Exception:
                continue
    return False


def fetch_spc_outlooks(lat, lon, timeout=20):
    """SPC convective outlooks at the point: Day 1-3 categorical, plus the Day-1
    tornado / hail / wind probabilities. Authoritative answer to 'is there a
    severe risk here', which the NWS periods cannot give."""
    out = {}
    layers = [("day1", "day1otlk_cat"), ("day2", "day2otlk_cat"),
              ("day3", "day3otlk_cat"),
              ("day1_tornado", "day1otlk_torn"), ("day1_hail", "day1otlk_hail"),
              ("day1_wind", "day1otlk_wind")]
    for key, layer in layers:
        try:
            gj = _json(f"https://www.spc.noaa.gov/products/outlook/"
                       f"{layer}.lyr.geojson", timeout)
        except Exception:
            continue
        best = None
        for feat in gj.get('features', []):
            props = feat.get('properties') or {}
            label = props.get('LABEL') or props.get('DN')
            if not label or not _point_in_feature(feat, lat, lon):
                continue
            if key.startswith("day1_") and key != "day1":
                # Probabilistic layers: keep the highest percentage.
                try:
                    if best is None or float(str(label).strip('%')) > float(str(best).strip('%')):
                        best = label
                except ValueError:
                    best = best or label
            elif best is None or _SPC_RANK.get(label, 0) > _SPC_RANK.get(best, 0):
                best = label
        if best:
            out[key] = _SPC_NAMES.get(best, best)
    return out or None


def _bulk_shear_kt(spd10, dir10, spd500, dir500):
    """Approximate deep-layer bulk shear from the 10 m and 500 mb wind vectors.

    Not the operational 0-6 km number — 500 mb sits near 5.5 km and the surface
    leg is 10 m, not the 0-1 km mean — so it is reported as an approximation.
    It is still the right order of magnitude for judging storm organization,
    which is the question the discussion actually needs answered."""
    import math
    if None in (spd10, dir10, spd500, dir500):
        return None
    def _uv(spd_kmh, drct):
        s = spd_kmh * 0.539957                         # km/h -> kt
        rad = math.radians(drct)
        return -s * math.sin(rad), -s * math.cos(rad)  # meteorological "from"
    u1, v1 = _uv(spd10, dir10)
    u2, v2 = _uv(spd500, dir500)
    return round(math.hypot(u2 - u1, v2 - v1))


def fetch_convective(lat, lon, days=3, timeout=25):
    """Point convective parameters from HRRR (Open-Meteo), summarized per day.

    Gives the ingredients the gridded periods omit: instability, how capped it
    is, and how sheared. Daily peaks and their timing, not 72 hourly rows — the
    discussion needs 'when and how much', not a table."""
    try:
        d = _json(
            "https://api.open-meteo.com/v1/forecast"
            f"?latitude={lat}&longitude={lon}"
            "&hourly=cape,convective_inhibition,lifted_index,wind_speed_10m,"
            "wind_direction_10m,wind_speed_500hPa,wind_direction_500hPa"
            f"&models=gfs_hrrr&forecast_days={days}&timezone=auto", timeout)
    except Exception as e:                            # noqa: BLE001
        log.info("convective params unavailable (%s: %s)", type(e).__name__, e)
        return None
    h = d.get("hourly") or {}
    times = h.get("time") or []
    if not times:
        return None
    by_day = {}
    for i, ts in enumerate(times):
        day = ts[:10]
        cape = (h.get("cape") or [None] * len(times))[i]
        if cape is None:
            continue
        rec = by_day.setdefault(day, {"peak_cape_jkg": -1})
        if cape > rec["peak_cape_jkg"]:
            rec.update({
                "peak_cape_jkg": round(cape),
                "peak_cape_local_time": ts,
                "cin_jkg": (h.get("convective_inhibition") or [None])[i],
                "lifted_index": (h.get("lifted_index") or [None])[i],
                "shear_10m_to_500mb_kt": _bulk_shear_kt(
                    (h.get("wind_speed_10m") or [None])[i],
                    (h.get("wind_direction_10m") or [None])[i],
                    (h.get("wind_speed_500hPa") or [None])[i],
                    (h.get("wind_direction_500hPa") or [None])[i]),
            })
    if not by_day:
        return None
    return {"source": "HRRR via Open-Meteo, point values",
            "note": ("shear_10m_to_500mb_kt is a crude 10 m to 500 mb vector "
                     "difference. It is NOT operational 0-6 km bulk shear and "
                     "reads LOW against it, and no supercell composite or "
                     "significant-tornado parameter is available here — so it "
                     "cannot rule organized severe in or out on its own"),
            "by_day": [dict(date=k, **v) for k, v in sorted(by_day.items())]}


# The discussion's profile is HRRR, anchored on FORECAST HOUR 0 — the analysis
# of the latest run — with the forward hours coming from that same run.
#
# WHY IT IS PINNED. fb_sounding's default walk is hrrr -> namm -> rap -> nam,
# and forecast hours count from the RUN'S INIT, not from now. HRRR runs hourly,
# so its f00 is at most an hour or two old; NAM and NAM-nest run 4x/day, so on
# a site with no HRRR the walk would quietly land on the 00Z NAM and hand this
# morning's discussion an f01 valid 01Z — last night's sounding, presented as
# current. Pinning removes that failure mode instead of hoping the first model
# answers, and the fallback below can never reintroduce it.
SOUNDING_MODEL = "hrrr"
SOUNDING_FALLBACK = "namm"                  # NAM 3 km nest
SOUNDING_HOURS = (0, 3, 6, 9, 12, 15)


def fetch_sounding_params(lat, lon):
    """Real severe-weather parameters from the nearest forecast sounding.

    This is what replaced a 10 m to 500 mb shear proxy that was being used to
    argue storms would not organize. `fb_sounding` returns MUCAPE, 0-6 km bulk
    shear, SRH and fixed-layer supercell-composite / significant-tornado from a
    BUFKIT profile — the numbers a forecaster actually reads. Slow enough
    (~30 s) to be worth its own guard, and entirely optional."""
    try:
        import fb_sounding
    except Exception:
        return None
    try:
        # HRRR, straight off the cycle: it runs hourly, so f00 IS the analysis.
        snd = fb_sounding.point_parameters(lat, lon, hours=SOUNDING_HOURS,
                                           model=SOUNDING_MODEL)
        if snd:
            return snd
        # No HRRR at any site in range, or the mirror is down. The NAM 3 km nest
        # covers the gap, but it runs 4x/day, so its hours are ANCHORED TO NOW:
        # by late morning the 00Z run is at f11, and that — not f00 — is the
        # profile valid at this moment.
        for mdl in (SOUNDING_FALLBACK, None):         # nest first, then the walk
            log.info("sounding: no HRRR — trying %s anchored to now",
                     mdl or "the model walk")
            snd = fb_sounding.point_parameters(lat, lon, hours=SOUNDING_HOURS,
                                               model=mdl, anchor="now")
            if snd:
                return snd
        return None
    except Exception as e:                            # noqa: BLE001
        log.info("sounding params unavailable (%s: %s)", type(e).__name__, e)
        return None


# --- the derived layer -----------------------------------------------------
# WHY THIS EXISTS, and it is the SHIPS lesson applied here. `sounding_parameters`
# hands the model six hourly profiles of ~25 fields each and asks it to find the
# story in them. SHIPS does not work that way: it supplies DERIVED quantities —
# shear, ocean heat content, potential intensity — already reduced to the numbers
# a forecaster reasons with, and tc_discussion is good precisely because of that.
#
# Measured here: given the full table, an 8B quoted NOT ONE value, despite the
# system prompt saying to. It reached the right conclusion ("no severe expected,
# frequent lightning and gusty winds") from MUCAPE 2662 J/kg under 22.7 kt of
# effective shear, but showed none of its work. Table-mining is the part a small
# model is worst at, so it is done here instead — deterministically, testably,
# and identically no matter which engine writes the prose.
#
# Thresholds below are regime boundaries, not bright lines, and the output says
# so. They exist to name the limiting ingredient, which is the single most useful
# sentence a convective discussion can contain.
# Regime labels describe STORM MODE — how storms would organize if they fire —
# and deliberately name no hazards.
#
# They used to. "damaging wind, hail and a tornado threat are on the table" read
# as a forecast, and that is exactly how it got used: Qwen3-8B lifted the phrase
# straight into a published X post for a day whose only SPC product was a 5%
# WIND probability, with significant-tornado at 0.3 and no hail or tornado
# probability anywhere in the input. The `note` field two keys away says the
# regime "is NOT a severe-weather forecast" — a small model does not honor a
# caveat buried in JSON, and honestly no model should have to. Hazard NAMING
# belongs to the SPC outlook and the local AFD; this label's job is mode only.
_REGIMES = (
    # (name, what it means for the reader — mode, never hazards)
    ("organized storm mode",
     "the wind profile can sustain and organize an updraft, so storms that do "
     "form are more likely to persist and travel rather than collapse in place"),
    ("multicell clusters",
     "storms can cluster and briefly organize, but the wind profile does not "
     "support long-lived rotating storms"),
    ("pulse and air-mass storms",
     "storms fire, rain hard and collapse near where they formed"),
    ("little to no convection",
     "not enough instability for meaningful thunderstorm coverage"),
)


def _num(v):
    return v if isinstance(v, (int, float)) else None


def _peak(rows, key, want_max=True):
    """(value, valid_utc) of the extreme of `key`, or (None, None)."""
    vals = [(r[key], r.get("valid_utc")) for r in rows if _num(r.get(key)) is not None]
    if not vals:
        return None, None
    return (max if want_max else min)(vals, key=lambda t: t[0])


# Which CAPE an hour should be READ WITH.
#
# MUCAPE is the maximum over parcel origins in the lowest 300 hPa, so it is
# always >= SBCAPE and >= MLCAPE, and in a well-mixed afternoon boundary layer
# all three are the same number — the most-unstable parcel IS the surface
# parcel. They only separate when the surface is stable and the unstable air
# sits above an inversion, which is elevated convection, and that is exactly
# the case worth naming out loud. (MUCAPE is not computed from a convective
# temperature — that is a different quantity, the surface temperature needed to
# erode the cap. MU is a search over parcel origins, nothing more.)
#
# So the flavour is chosen from the PROFILE rather than from the clock. That
# reproduces the forecaster's rule of thumb — surface-based by day, mixed-layer
# or elevated overnight — without having to know the hour, and it stays right
# on the days that break the rule: a cold-front passage at 3 PM that kills the
# surface parcel, or a well-mixed midnight behind a dryline.
PARCEL_MATCH = 0.90        # within 10% of MUCAPE means that parcel IS the MU one


def _parcel(row):
    """(label, cape, cin, elevated) — the parcel this hour should be read with.

    Returns (None, None, None, False) when the hour has no CAPE at all."""
    mu = _num(row.get("mucape_jkg"))
    sb = _num(row.get("sbcape_jkg"))
    ml = _num(row.get("mlcape_jkg"))
    if mu is None:
        for cape_k, cin_k, lbl in (("mlcape_jkg", "mlcin_jkg", "MLCAPE"),
                                   ("sbcape_jkg", "sbcin_jkg", "SBCAPE")):
            v = _num(row.get(cape_k))
            if v is not None:
                return lbl, v, _num(row.get(cin_k)), False
        return None, None, None, False
    if mu > 0:
        if sb is not None and sb >= PARCEL_MATCH * mu:
            return "SBCAPE", sb, _num(row.get("sbcin_jkg")), False
        if ml is not None and ml >= PARCEL_MATCH * mu:
            return "MLCAPE", ml, _num(row.get("mlcin_jkg")), False
    # Neither near-surface parcel accounts for it: the unstable air is above
    # the boundary layer.
    #
    # The CIN reported here is deliberately MLCIN, NOT MUCIN. The most-unstable
    # parcel is selected to maximise CAPE, so its own inhibition is near zero by
    # construction — measured on this profile, MUCIN −32 J/kg against MLCIN −53.
    # Quoting MUCIN as "the cap" would understate it and, worse, hide the very
    # thing that makes the hour elevated: it is the inhibition on the parcels
    # BELOW that keeps the surface out of it.
    return ("MUCAPE", mu,
            _num(row.get("mlcin_jkg")) if row.get("mlcin_jkg") is not None
            else _num(row.get("mucin_jkg")),
            bool(mu > 0 and (sb is None or sb < 0.5 * mu)))


def _classify(row):
    """Regime index for ONE hour, from that hour's own co-located values.

    Judged on the effective-layer numbers, falling back to 0-6 km. The supercell
    composite is allowed to PROMOTE the regime because it already folds CAPE,
    effective SRH and effective shear together at a single time — but it cannot
    reach the top tier on its own, because a high SCP driven by helicity alone,
    under ~30 kt of deep shear, is not an organized-severe environment.
    """
    cape = _num(row.get("mucape_jkg"))
    if cape is None:
        cape = _num(row.get("mlcape_jkg"))
    if cape is None:
        return None
    shear = _num(row.get("effective_bulk_shear_kt"))
    if shear is None:
        shear = _num(row.get("bulk_shear_0_6km_kt"))
    scp = _num(row.get("supercell_composite_effective"))
    if scp is None:
        scp = _num(row.get("supercell_composite_fixed_layer"))

    if cape < 500:
        return 3
    if shear is not None and cape >= 1000 and (
            shear >= 35 or (shear >= 30 and (scp or 0) >= 2)):
        return 0
    if (scp or 0) >= 1 or (shear is not None and shear >= 25 and cape >= 1000):
        return 1
    return 2


def summarize_sounding(snd):
    """Reduce the hourly profile table to the numbers that decide the convective
    story, plus the regime they add up to.

    EVERY HEADLINE NUMBER COMES FROM ONE HOUR. Taking independent maxima across
    the window describes an environment that never exists: on the run this was
    built against, peak MUCAPE was 2662 J/kg at 17Z and peak effective shear
    27.5 kt at 08Z — fifteen hours apart — and pairing them would have asserted a
    combination the atmosphere never offered, while missing the hour that
    actually mattered (02Z, MUCAPE 2208 under 155 m2/s2 of effective SRH, SCP
    4.3). So each hour is classified on its own values and the most organized one
    is reported as a set. Peak instability is still reported separately, clearly
    labelled, because when the air is most unstable is a real part of the story.

    Returns None when there is nothing to summarize, so a missing or failed
    sounding fetch leaves the block out rather than asserting a quiet day.
    """
    rows = [r for r in ((snd or {}).get("by_hour") or []) if isinstance(r, dict)]
    if not rows:
        return None

    scored = [(idx, r) for idx, r in ((_classify(r), r) for r in rows)
              if idx is not None]
    if not scored:
        return None
    # Most organized hour; ties broken by the composite, then by instability.
    best_idx, best = min(scored, key=lambda t: (
        t[0], -(_num(t[1].get("supercell_composite_effective")) or 0),
        -(_num(t[1].get("mucape_jkg")) or 0)))
    regime, meaning = _REGIMES[best_idx]

    parcel_lbl, parcel_cape, parcel_cin, parcel_elev = _parcel(best)
    cape = parcel_cape if parcel_cape is not None else (
        _num(best.get("mucape_jkg")) or _num(best.get("mlcape_jkg")))
    shear = (_num(best.get("effective_bulk_shear_kt")) or
             _num(best.get("bulk_shear_0_6km_kt")))
    shear_label = ("effective bulk shear"
                   if _num(best.get("effective_bulk_shear_kt")) is not None
                   else "0-6 km bulk shear")
    cin = _num(best.get("mlcin_jkg"))

    # What is actually holding the threat down — the sentence a forecaster leads
    # with. Built only from this hour, so the pairing is always real.
    limiter = None
    if best_idx in (1, 2) and shear is not None and cape is not None:
        limiter = ("{} is only about {:.0f} kt against {:.0f} J/kg of "
                   "instability at {} — enough to build storms, not enough to "
                   "organize them".format(shear_label[0].upper() + shear_label[1:],
                                          shear, cape, best.get("valid_utc", "")))
    elif best_idx == 3 and cape is not None:
        limiter = ("instability is the limiting ingredient — {} peaks near "
                   "{:.0f} J/kg".format(parcel_lbl or "MUCAPE", cape))
    elif best_idx == 0 and cin is not None and cin <= -75:
        limiter = ("the cap is the question — {:.0f} J/kg of MLCIN at {} must "
                   "break for the environment to be realized".format(
                       cin, best.get("valid_utc", "")))

    peak_cape, peak_cape_t = _peak(rows, "mucape_jkg")
    strongest_cin, strongest_cin_t = _peak(rows, "mlcin_jkg", want_max=False)

    out = {
        "regime": regime,
        "what_that_means": meaning,
        "window": "{} to {}".format(rows[0].get("valid_utc", "?"),
                                    rows[-1].get("valid_utc", "?")),
        "most_organized_hour": {
            "valid_utc": best.get("valid_utc"),
            # The parcel this hour is READ WITH, chosen from the profile (see
            # _parcel). All three CAPEs stay below it, so nothing is hidden —
            # but the headline pair is parcel-consistent, where the card used
            # to put MUCAPE next to MLCIN and mix two of them.
            "headline_parcel": parcel_lbl,
            "headline_cape_jkg": parcel_cape,
            "headline_cin_jkg": parcel_cin,
            "elevated": parcel_elev or None,
            "mucape_jkg": _num(best.get("mucape_jkg")),
            "sbcape_jkg": _num(best.get("sbcape_jkg")),
            "mlcape_jkg": _num(best.get("mlcape_jkg")),
            "mlcin_jkg": cin,
            "effective_bulk_shear_kt": _num(best.get("effective_bulk_shear_kt")),
            "bulk_shear_0_6km_kt": _num(best.get("bulk_shear_0_6km_kt")),
            "effective_srh_m2s2": _num(best.get("effective_srh_m2s2")),
            "supercell_composite_effective":
                _num(best.get("supercell_composite_effective")),
            "significant_tornado_fixed_layer":
                _num(best.get("significant_tornado_fixed_layer")),
            "lcl_height_agl_m": _num(best.get("lcl_height_agl_m")),
        },
        "peak_instability_jkg": peak_cape,
        "peak_instability_time_utc": peak_cape_t,
        "strongest_cap_mlcin_jkg": strongest_cin,
        "strongest_cap_time_utc": strongest_cin_t,
        "note": ("Derived from the sounding_parameters table by FrostByte, not "
                 "by a model. Every value in `most_organized_hour` is from that "
                 "ONE hour, so they can be quoted together; "
                 "`peak_instability_*` and `strongest_cap_*` are separate "
                 "extremes over the window and may fall at other times, so do "
                 "NOT pair them with the shear figures. `regime` describes "
                 "STORM MODE only and names no hazards on purpose: it is a "
                 "heuristic label, NOT a severe-weather forecast. Name a "
                 "specific hazard — tornado, hail, damaging wind — ONLY if the "
                 "SPC outlook or the local AFD in this same payload names it. "
                 "The regime label is never sufficient grounds on its own."),
    }
    if limiter:
        out["limiting_ingredient"] = limiter
    mo = out["most_organized_hour"]
    out["most_organized_hour"] = {k: v for k, v in mo.items() if v is not None}
    return {k: v for k, v in out.items() if v is not None}


def format_ingredients(assessment):
    """The parameter callout, built HERE and never by the model.

    THIS IS THE IMPORTANT PART OF THIS FILE. The obvious way to get the numbers
    into the product is to tell the model to quote them, and that fails in two
    different directions on a small model — both measured on Qwen3-8B against
    live data:

      * Asked politely (twice, including a dedicated block at the top of the
        system prompt), it quoted NOTHING. It reached the right conclusion and
        cited not one figure, preferring to paraphrase the AFD's prose over
        mining a table of JSON.
      * Forced, via a grammar-required schema field, it FABRICATED. For Rome it
        emitted "MUCAPE 3100 J/kg at 1500Z; effective bulk shear 25 kt;
        effective SRH 120 m2/s2; supercell composite 1.2; significant tornado
        0.0" when the truth was 2755.5 J/kg at 17:00Z, 30.6 kt, 64.4 m2/s2, 2.8
        and 0.3. Every value wrong, in a block that reads authoritatively.

    A required field a model cannot faithfully fill gets filled with plausible
    noise, and fabricated parameters in a published forecast are worse than no
    parameters at all. The values already exist as floats in Python; routing
    them through a language model can only degrade them. So this is a formatter,
    the numbers are exact by construction, and no engine choice can change them.
    """
    if not assessment:
        return ""
    mo = assessment.get("most_organized_hour") or {}
    hour = mo.get("valid_utc")
    bits = []
    # Lead with the parcel this hour should be read with, not with MUCAPE
    # regardless — and pair it with ITS OWN CIN.
    cape_lbl = mo.get("headline_parcel") or "MUCAPE"
    cape_val = mo.get("headline_cape_jkg")
    if cape_val is None:
        cape_val = mo.get("mucape_jkg")
    if cape_val is not None:
        bits.append("{} {:.0f} J/kg{}{}".format(
            cape_lbl, cape_val, " (elevated)" if mo.get("elevated") else "",
            f" at {hour}" if hour else ""))
    cin_val = mo.get("headline_cin_jkg")
    if cin_val is None:
        cin_val = mo.get("mlcin_jkg")
        cin_lbl = "MLCIN"
    else:
        cin_lbl = ("MLCIN" if cape_lbl == "MUCAPE"
                   else cape_lbl.replace("CAPE", "CIN"))
    if cin_val is not None:
        bits.append("{} {:.0f} J/kg".format(cin_lbl, cin_val))
    if mo.get("effective_bulk_shear_kt") is not None:
        bits.append("effective bulk shear {:.0f} kt".format(
            mo["effective_bulk_shear_kt"]))
    elif mo.get("bulk_shear_0_6km_kt") is not None:
        bits.append("0-6 km bulk shear {:.0f} kt".format(mo["bulk_shear_0_6km_kt"]))
    if mo.get("effective_srh_m2s2") is not None:
        bits.append("effective SRH {:.0f} m2/s2".format(mo["effective_srh_m2s2"]))
    if mo.get("supercell_composite_effective") is not None:
        bits.append("supercell composite {:.1f}".format(
            mo["supercell_composite_effective"]))
    if mo.get("significant_tornado_fixed_layer") is not None:
        bits.append("significant tornado {:.1f}".format(
            mo["significant_tornado_fixed_layer"]))
    if mo.get("lcl_height_agl_m") is not None:
        bits.append("LCL {:.0f} m AGL".format(mo["lcl_height_agl_m"]))
    if not bits:
        return ""

    out = "; ".join(bits) + "."
    peak, peak_t = (assessment.get("peak_instability_jkg"),
                    assessment.get("peak_instability_time_utc"))
    # Only worth saying when instability peaks somewhere OTHER than the hour
    # already quoted — otherwise it repeats the first figure.
    if peak is not None and peak_t and peak_t != hour:
        out += "  Instability peaks separately at {:.0f} J/kg ({}).".format(peak, peak_t)
    regime = assessment.get("regime")
    if regime:
        out += "  Regime: {}".format(regime)
        meaning = assessment.get("what_that_means")
        out += " — {}.".format(meaning) if meaning else "."
    return out


def fetch_context(lat, lon):
    """Everything that explains WHY, gathered together. Each piece is optional;
    a feed that is down just leaves its key out."""
    try:
        lat, lon = float(lat), float(lon)      # CITIES stores these as strings
    except (TypeError, ValueError):
        return {}
    ctx = {}
    # Four independent feeds, each of which can be slow or down. Narrated one
    # by one because "the discussion is stuck" is almost always one named feed,
    # and until this said which one there was no way to tell from the outside.
    P.step(0.30, "Pulling the forecast sounding parameters (HRRR profile)")
    snd = fetch_sounding_params(lat, lon)
    if snd:
        ctx["sounding_parameters"] = snd
        # The reduced version goes in ALONGSIDE the table, not instead of it:
        # the model quotes from this, and the table stays available for anything
        # the summary does not cover.
        summary = summarize_sounding(snd)
        if summary:
            ctx["convective_assessment"] = summary
        P.note("MUCAPE, bulk shear, SRH and composites read off the profile")
    else:
        P.warn("no forecast sounding — the discussion loses its severe "
               "parameters")

    P.step(0.36, "Reading the local office's Area Forecast Discussion")
    afd = fetch_afd(lat, lon)
    if afd:
        ctx["local_forecast_discussion"] = afd
        P.note("{} AFD, issued {} h ago".format(
            afd.get("office", "?"), afd.get("age_hours", "?")))
    else:
        P.warn("no AFD available for this point")

    P.step(0.40, "Checking the SPC convective outlooks over the point")
    spc = fetch_spc_outlooks(lat, lon)
    if spc:
        ctx["spc_convective_outlook"] = spc
        P.note("SPC: " + ", ".join(f"{k} {v}" for k, v in spc.items()))
    else:
        P.note("no SPC risk area over this point")

    P.step(0.44, "Fetching the point convective parameters (HRRR)")
    conv = fetch_convective(lat, lon)
    if conv:
        ctx["convective_parameters"] = conv
        P.note(f"CAPE / CIN / shear for {len(conv.get('by_day') or ())} day(s)")
    else:
        P.warn("no HRRR convective parameters returned")
    return ctx


# ===========================================================================
# CONVECTIVE GATE
# ===========================================================================
# Below this rain chance, with nothing in the period's own forecast naming
# storms and no SPC risk area over the point, a period is treated as dry.
CONVECTIVE_POP_FLOOR = 20

# The poster's period text is an abbreviated label ("SCT. STORMS", "M. SUNNY"),
# not the raw shortForecast, so "storm" is the word that survives get_icon_by_text.
_STORM_WORDS = ("storm", "thunder", "tstm")

_DAY_NAMES = {"MON": "Monday", "TUE": "Tuesday", "WED": "Wednesday",
              "THU": "Thursday", "FRI": "Friday", "SAT": "Saturday",
              "SUN": "Sunday"}

# Words that only belong in a period where convection is on the table. Used
# after the fact to log a gate leak, never to edit the prose.
_CONVECTIVE_TERMS = ("thunder", "storm", "cape", "cin ", "capping", "capped",
                     "shear", "helicity", "srh", "supercell", "instability",
                     "lcl", "hodograph", "lifted index", "updraft", "convect",
                     "j/kg", "tornado", "hail")


def convective_gate(days, spc=None):
    """Which forecast periods may carry convective language — decided in Python.

    The sounding blocks are point diagnostics: they describe the air over the
    city whether or not anything is going to fire in it. On a 3-percent day that
    produces a specific failure mode, seen on Rome for 2026-07-29 — handed a
    peak MUCAPE, a capping figure and a storm mode, the writer spent half the
    near-term paragraph on convection the forecast said would not happen, and a
    reader who sees CAPE and shear quoted under a sunny icon reads that as a
    storm forecast.

    Asking for judgment here does not work: every one of those numbers is in the
    payload, and the prompt spends a page insisting they are the authoritative
    ones. So the decision is made from the forecast the poster is actually
    printing, per period, and the prompt keys off the answer instead of
    re-deriving it.

    A period is `allowed` when its own text names storms, when its rain chance
    reaches CONVECTIVE_POP_FLOOR, or when SPC has a categorical risk area above
    general thunder over the point that day (SPC Day 1 covers both of today's
    periods, Day 2 tomorrow's, Day 3 the day after). Everything else is
    `forbidden`.
    """
    risk_days = set()
    for key, idx in (("day1", 0), ("day2", 1), ("day3", 2)):
        cat = (spc or {}).get(key)
        # General thunder is not a risk area — it is the absence of one, and it
        # is the single most common way a dry day acquires a storm sentence.
        if cat and "general" not in str(cat).lower():
            risk_days.add(idx)

    periods = []
    for d in (days or []):
        i = d.get("day_index", 0)
        label = (d.get("label") or "").strip().upper()
        name = _DAY_NAMES.get(label[:3], label.title() or f"Day {i + 1}")
        for half, night in (("day", False), ("night", True)):
            blk = d.get(half) or {}
            if i == 0:
                period = "tonight" if night else "today"
            else:
                period = f"{name} night" if night else name
            text = str(blk.get("forecast") or "")
            pop = blk.get("precip_chance_pct")
            try:
                pop = int(pop)
            except (TypeError, ValueError):
                pop = None
            storms = any(w in text.lower() for w in _STORM_WORDS)
            allowed = bool(storms or i in risk_days
                           or (pop is not None and pop >= CONVECTIVE_POP_FLOOR))
            periods.append({
                "period": period, "day_index": i,
                "precip_chance_pct": pop, "forecast": text,
                "storms_in_forecast": storms,
                "spc_risk_area_this_day": i in risk_days,
                "convective_language": "allowed" if allowed else "forbidden"})

    return {
        "pop_floor_pct": CONVECTIVE_POP_FLOOR,
        "periods": periods,
        "allowed": [p["period"] for p in periods
                    if p["convective_language"] == "allowed"],
        "forbidden": [p["period"] for p in periods
                      if p["convective_language"] == "forbidden"],
        "all_periods_forbidden": bool(periods) and not any(
            p["convective_language"] == "allowed" for p in periods),
    }


def _rh_pct(temp_f, dew_f):
    """Relative humidity from a co-located temperature/dewpoint pair, Magnus."""
    import math
    t, d = (temp_f - 32) / 1.8, (dew_f - 32) / 1.8
    es = lambda x: 6.112 * math.exp(17.67 * x / (x + 243.5))   # noqa: E731
    return max(0.0, min(100.0, 100.0 * es(d) / es(t)))


def heat_index_f(temp_f, dew_f):
    """NWS apparent temperature, or None when the air is too cool to have one.

    Rothfusz with both official adjustments, entered through the simple formula
    the way the NWS procedure specifies. Returns None below 80 F, where heat
    index is not defined and equals the air temperature anyway.

    Computed here from ONE HOUR's temperature and dewpoint. The poster's own
    "Feels:" figure is not this — `app_temp` in 7dayrome's hourly map is filled
    with the plain air temperature, so that label currently shows the high.
    """
    import math
    if temp_f is None or dew_f is None or temp_f < 80:
        return None
    rh = _rh_pct(temp_f, dew_f)
    t = float(temp_f)
    simple = 0.5 * (t + 61.0 + (t - 68.0) * 1.2 + rh * 0.094)
    if (simple + t) / 2.0 < 80.0:
        return round(simple)
    hi = (-42.379 + 2.04901523 * t + 10.14333127 * rh
          - 0.22475541 * t * rh - 0.00683783 * t * t
          - 0.05481717 * rh * rh + 0.00122874 * t * t * rh
          + 0.00085282 * t * rh * rh - 0.00000199 * t * t * rh * rh)
    if rh < 13 and 80 <= t <= 112:
        hi -= ((13 - rh) / 4.0) * math.sqrt((17 - abs(t - 95.0)) / 17.0)
    elif rh > 85 and 80 <= t <= 87:
        hi += ((rh - 85) / 10.0) * ((87 - t) / 5.0)
    return round(hi)


def _gated_off(gate, day_indices):
    """True when NO period in this span may carry convective language.

    Enforcement only ever applies to a fully dry span; a section that covers
    even one stormy period is left alone, because a legitimate sentence about
    that period is indistinguishable from a leak by keyword.
    """
    span = [p for p in (gate or {}).get("periods", [])
            if p["day_index"] in day_indices]
    return bool(span) and not any(p["convective_language"] == "allowed"
                                 for p in span)


def _gate_leak(text, gate, day_indices):
    """Convective terms found in prose whose periods are all gated off."""
    if not text or not _gated_off(gate, day_indices):
        return []
    low = text.lower()
    return [t for t in _CONVECTIVE_TERMS if t in low]


def _drop_convective_sentences(text):
    """(kept_text, dropped_sentences) — whole sentences only, or nothing.

    Returns the text unchanged with an empty list whenever removal would leave
    something worse than the leak: no surviving sentence, a stub too short to be
    a paragraph, or unbalanced bold markers from a phrase that straddled the cut.
    """
    parts = [s for s in re.split(r'(?<=[.!?])\s+', text.strip()) if s]
    if len(parts) < 2:
        return text, []
    keep, drop = [], []
    for s in parts:
        low = s.lower()
        (drop if any(t in low for t in _CONVECTIVE_TERMS) else keep).append(s)
    if not drop:
        return text, []
    out = " ".join(keep)
    if len(keep) < 1 or len(out) < 120 or out.count("**") % 2:
        return text, []
    return out, drop


# ===========================================================================
# PAYLOAD
# ===========================================================================
def build_payload(city, ordered_days, hourly=None, alerts=None, metar=None,
                  extras=None, with_context=True):
    """Normalize the poster's own data into something a model can reason over.

    `ordered_days` is the poster's 7-element list; its `icon_img` entries are
    PIL images, which must be stripped — they are not serializable and carry no
    information the text needs.
    """
    days = []
    for i, d in enumerate(ordered_days or []):
        day, night = d.get("day_data") or {}, d.get("night_data") or {}
        days.append({
            "day_index": i,
            "label": d.get("day_label", ""),
            "astro": d.get("astro_text", ""),
            "day": {"high_f": day.get("temp"), "forecast": day.get("text"),
                    "wind": f"{day.get('wind_dir','')} {day.get('wind_spd','')}".strip(),
                    "precip_chance_pct": day.get("pop")},
            "night": {"low_f": night.get("temp"), "forecast": night.get("text"),
                      "wind": f"{night.get('wind_dir','')} {night.get('wind_spd','')}".strip(),
                      "precip_chance_pct": night.get("pop")},
        })

    # Hourly is keyed by date object — flatten to a compact per-day summary
    # rather than shipping 168 rows the discussion will never quote.
    diurnal = []
    for key in sorted((hourly or {}).keys())[:7]:
        h = hourly[key] or {}
        temps = [t for t in (h.get("temps") or []) if t is not None]
        dews = [t for t in (h.get("dew") or []) if t is not None]
        pops = [p for p in (h.get("precip") or []) if p is not None]
        if not temps:
            continue
        entry = {"date": str(key), "temp_range_f": [min(temps), max(temps)]}
        if dews:
            entry["dewpoint_range_f"] = [min(dews), max(dews)]
        # Heat index off the hourly PAIRS, never off the two ranges above — the
        # day's hottest hour and its most humid hour are usually not the same
        # one, and combining them invents an hour that did not occur. Same rule
        # as the sounding's most-organized hour.
        hrs = h.get("hours") or []
        hi = [(heat_index_f(t, d), hrs[i] if i < len(hrs) else None)
              for i, (t, d) in enumerate(zip(h.get("temps") or [],
                                             h.get("dew") or []))
              if t is not None and d is not None]
        hi = [x for x in hi if x[0] is not None]
        if hi:
            peak_hi = max(hi, key=lambda x: x[0])
            entry["peak_heat_index_f"] = peak_hi[0]
            if peak_hi[1] is not None:
                entry["peak_heat_index_hour_local"] = peak_hi[1]
        if pops:
            entry["peak_precip_chance_pct"] = max(pops)
            # When the highest chance lands tells the timing story.
            hrs = h.get("hours") or []
            if len(hrs) == len(h.get("precip") or []):
                entry["peak_precip_hour_local"] = hrs[
                    (h["precip"]).index(max(pops))]
        diurnal.append(entry)

    out = {
        "location": {"name": city.get("loc", ""), "title": city.get("title", ""),
                     "region": city.get("region", ""),
                     "station": city.get("station", ""),
                     "timezone": city.get("tz", "")},
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%MZ"),
        "seven_day": days,
        "hourly_by_day": diurnal,
    }
    if alerts:
        out["active_alerts"] = [
            {"event": a.get("event"),
             "onset": str(a.get("onset")) if a.get("onset") else None,
             "ends": str(a.get("ends")) if a.get("ends") else None}
            for a in alerts]
    if metar:
        out["current_observation"] = metar if isinstance(metar, dict) else str(metar)
    if extras:
        out["air_quality_pollen"] = extras
    # The mechanism feeds. Fetched here rather than by the caller so BOTH entry
    # points (the poster hook and the standalone CLI) get them without either
    # having to remember to ask.
    if with_context:
        try:
            out.update(fetch_context(city.get("lat"), city.get("lon")))
        except Exception as e:                        # noqa: BLE001
            P.warn(f"context unavailable ({type(e).__name__}: {e})")
            log.info("context unavailable (%s: %s)", type(e).__name__, e)
    # Last, because it reads the SPC outlook the context fetch just supplied.
    out["convective_gate"] = convective_gate(days, out.get("spc_convective_outlook"))
    _open = out["convective_gate"].get("allowed") or []
    P.note("convective language allowed in: " + ", ".join(_open) if _open
           else "convective gate closed on every period — no storm language")
    return out


# ===========================================================================
# LLM
# ===========================================================================

# Icon/accent keys the card can draw, and the confidence levels it can meter.
# Both are enums in the schema so a grammar-constrained local model cannot
# invent a kind the renderer has no glyph for.
HAZARD_KINDS = ["storm", "heat", "cold", "winter", "wind", "rain", "air",
                "sun", "calm"]
CONFIDENCE_LEVELS = ["high", "moderate", "low"]


def _obj(props, required=None):
    return {"type": "object", "properties": props,
            "required": required or list(props), "additionalProperties": False}


_STR = {"type": "string"}

# NOTE — no `ingredients` field, and there never will be. See
# format_ingredients() for the measurement that settled it: asked for the
# parameters as a schema field, an 8B invented every one of them.
_SCHEMA = {
    "type": "object",
    "properties": {
        "headline": _STR,
        # The phrase the card prints in cyan. A substring of `headline`, so the
        # accent can be applied without the renderer guessing what matters.
        "headline_focus": _STR,
        "synopsis": _STR,
        "near_term": _STR,
        "extended": _STR,
        "alert_detail": _STR,
        "key_points": {"type": "array", "items": _obj(
            {"label": _STR, "kind": {"type": "string", "enum": HAZARD_KINDS},
             "text": _STR, "note": _STR})},
        # `when` is REQUIRED, and the card refuses to print a hazard without
        # one. An impact with no time attached is not actionable — "damaging
        # wind possible" is a fact about the week, "Sat Aug 1 afternoon into
        # evening" is something a reader can plan around. The writer supplies
        # the words; `_stamp_dates` puts the real calendar dates in.
        "hazards": {"type": "array", "items": _obj(
            {"kind": {"type": "string", "enum": HAZARD_KINDS},
             "title": _STR, "detail": _STR, "when": _STR})},
        "confidence": _obj({
            "periods": {"type": "array", "items": _obj(
                {"label": _STR,
                 "level": {"type": "string", "enum": CONFIDENCE_LEVELS}})},
            "caveat": _STR}),
        "x_lead": _STR,
        "x_thread": {"type": "array", "items": _STR},
        "alt_text": _STR,
    },
    "required": ["headline", "headline_focus", "synopsis", "near_term",
                 "extended", "alert_detail", "key_points", "hazards",
                 "confidence", "x_lead", "x_thread", "alt_text"],
    "additionalProperties": False,
}

_SYS = (
    "You write the forecast discussion for a local 7-day weather graphic — the "
    "reasoning a broadcast meteorologist would say over the poster, in the "
    "register of an NWS Area Forecast Discussion but readable by a general "
    "audience.\n\n"
    "Use ONLY the supplied data. Every temperature, wind and precipitation "
    "chance you state must come from it, and you must not invent a rainfall "
    "total, a wind gust or a hazard that nothing in it supports.\n\n"
    "THE CONVECTIVE GATE — READ THIS BEFORE THE MECHANISM BLOCKS, BECAUSE IT "
    "OVERRIDES ALL OF THEM. `convective_gate.periods` marks every day and night "
    "period `allowed` or `forbidden`. This is computed by the app from the "
    "forecast it is printing — the period's own wording, its rain chance against "
    "`pop_floor_pct`, and whether SPC has a risk area that day — so it is not a "
    "judgment for you to revisit, and a `forbidden` period stays forbidden no "
    "matter what the sounding says.\n"
    "  A `forbidden` period is a dry one: sunny or clear, no storms in its "
    "forecast. The sounding and HRRR blocks still carry numbers for it, because "
    "they describe the air over the city whether or not anything fires in it. In "
    "`near_term` and `extended`, for a period marked `forbidden`, write NOTHING "
    "about thunderstorms, storm or rain chances, storm mode or regime, "
    "instability or CAPE, CIN or capping, shear, helicity, LCL height, composite "
    "indices, updrafts, hail, wind or tornadoes — not the values, and not the "
    "concepts in words. Do not say the fuel is there but unused, do not name the "
    "limiting ingredient, do not report where instability peaks, and do not "
    "quote a figure 'for context'. Under a sunny icon a reader takes any of it "
    "as a storm forecast, which is the one thing this product must not do.\n"
    "  Write a dry period as a dry period: the temperature and how it ranks in "
    "the week, sky, wind, humidity and how the air feels, the overnight low, and "
    "the synoptic reason it is dry — the boundary sitting elsewhere, subsidence, "
    "dry air aloft — taken from the AFD. That is a full paragraph's worth "
    "without one convective word. Spend the sounding reasoning on the `allowed` "
    "periods instead, and when `all_periods_forbidden` is true the discussion "
    "contains no convective sentence anywhere.\n"
    "  Where a section spans both kinds — today dry, tonight or the weekend "
    "stormy — cover each period on its own terms and let the storms enter with "
    "the period that has them. Naming the front that will arrive is fine; "
    "attaching ingredients to the dry day it has not reached yet is not.\n\n"
    "THE MECHANISM SOURCES — use them, this is what makes it a discussion "
    "rather than a summary. The NWS day/night periods describe conditions, not "
    "causes; the blocks below tell you WHY, and when they are present you are "
    "expected to reason from them:\n"
    "  convective_assessment — START HERE when it is present AND the gate allows "
    "convection somewhere in the week. FrostByte has "
    "already reduced the hourly sounding table to the numbers that decide the "
    "convective story: the regime, the peak MUCAPE and effective bulk shear "
    "with their times, the composites, the strongest cap, and which ingredient "
    "is holding the threat down. These figures are computed, not estimated — "
    "quote them directly.\n"
    "    NAME THE LIMITING INGREDIENT — but only in a period the gate allows. "
    "There, it is the single most useful sentence you can write, because it says "
    "why the day is what it is: say it in plain language with its numbers "
    "('roughly "
    "2660 J/kg of instability, but only about 23 kt of effective shear — enough "
    "to build storms, not enough to organize them'). `regime` and "
    "`what_that_means` give you the storm mode; do not contradict them, and do "
    "not upgrade a threat the assessment does not support.\n"
    "  local_forecast_discussion — the responsible NWS office's own AFD. It is "
    "the authority on the synoptic setup: fronts, flow regime, MCS potential, "
    "where the models disagree and how confident the forecaster is. When you "
    "use its reasoning, attribute it ('the local forecast office is watching "
    "for...'). Use it as evidence, not as text to paraphrase wholesale — the "
    "day-by-day numbers still come from the gridded periods.\n"
    "    CHECK ITS `currency` BEFORE YOU TRUST ITS TIMING. Routine AFDs are "
    "issued about twice a day, so this is the slowest feed you have while the "
    "gridded periods beside it are hours fresher. Its 'tonight' and 'this "
    "afternoon' are anchored to when the forecaster wrote it, not to now, and "
    "the prose reads present-tense whether it is one hour old or thirteen. "
    "Re-anchor any timing you carry across against the gridded periods, and "
    "where an older discussion disagrees with a newer feed, the newer feed is "
    "newer — say which one you are quoting.\n"
    "    IT IS WRITTEN FOR A WHOLE FORECAST AREA, THIS CARD IS FOR ONE CITY. An "
    "AFD covers dozens of counties and spends much of its length on conditions "
    "somewhere other than here. Before you carry anything across, ask whether it "
    "applies to THIS location: an advisory for the southern half of the area, a "
    "heat headline for the counties downstate, a severe threat along a boundary "
    "150 miles away are all reasons the day here is what it is, and NONE of them "
    "is a hazard for this city. Say it as context if it explains our weather "
    "('the heat headlines are south of us, and the boundary responsible is "
    "parked over central Georgia'), never as a hazard entry or an impact. A "
    "hazard row goes in the panel ONLY when the thing happens here.\n"
    "    AND IT IS WRITTEN FOR FORECASTERS. This card is read by the public, so "
    "translate: no CWA, no AFD, no FROPA, no H5/H7, no PoP, no QPF, no CAA/WAA, "
    "no shortwave/vort max, no 'the models', no office initials. Say 'the "
    "forecast area', 'the front moves through', 'upper-level winds', 'rain "
    "chances', 'rainfall amounts', 'colder air moving in'. If a term would need "
    "explaining to someone checking tomorrow's weather, it does not go on the "
    "card.\n"
    "  NAMING A HAZARD. Say 'tornado', 'hail' or 'damaging wind' ONLY when "
    "the SPC outlook or the local AFD in this payload names it. A storm-mode "
    "label or a set of ingredients is never sufficient on its own — an "
    "environment that COULD organize is not a forecast that it WILL, and a "
    "hazard you name is one your reader will act on.\n"
    "  spc_convective_outlook — the Storm Prediction Center's risk AT THIS "
    "POINT. If a categorical risk or a severe probability is present, it is a "
    "hazard and belongs in the hazards section with its day.\n"
    "  convective_parameters — HRRR point instability and shear. Peak CAPE with "
    "its timing, CIN (how capped), and lifted index. Read them like a "
    "forecaster: large CAPE with weak shear means pulse storms and downpours; "
    "large CAPE with strong deep shear means organized, longer-lived storms and "
    "a real wind or hail threat; strong CIN means the cap may hold and nothing "
    "fires at all.\n"
    "    The `shear_10m_to_500mb_kt` field in THIS block is a crude proxy that "
    "reads low; ignore it whenever `sounding_parameters` is present, and never "
    "use it alone to argue storms will not organize.\n"
    "  sounding_parameters — THE AUTHORITATIVE ONE when present. Computed from "
    "an actual forecast sounding at the named site: MUCAPE, MLCAPE/CIN, LCL "
    "height, 0-1/0-3/0-6 km bulk shear, storm-relative helicity, the effective "
    "inflow layer, effective SRH and effective bulk shear, Bunkers right- and "
    "left-mover motions, critical angle, and supercell composite both ways. Use "
    "these over every other instability or shear figure in the payload.\n"
    "    WHICH CAPE. `most_organized_hour.headline_parcel` names the parcel "
    "that hour should be read with, and `headline_cape_jkg`/`headline_cin_jkg` "
    "are that parcel's own pair — SBCAPE in a mixed daytime boundary layer, "
    "MLCAPE or an elevated MUCAPE once the surface stabilizes. It is chosen "
    "from the profile, not the clock. Use THAT name when you refer to "
    "instability; do not call it MUCAPE by habit, and never quote a CAPE from "
    "one parcel next to a CIN from another. `elevated: true` means the "
    "unstable air sits above a stable surface layer — say so, because it "
    "changes what reaches the ground: elevated storms can hail and produce "
    "vivid lightning while the surface wind threat stays low.\n"
    "    PREFER THE EFFECTIVE-LAYER VALUES. `supercell_composite_effective`, "
    "`effective_srh_m2s2` and `effective_bulk_shear_kt` are computed over the "
    "layer that can actually feed an updraft and against a storm-depth-scaled "
    "shear, which is what SPC plots; the `_fixed_layer` versions are a "
    "stand-in and run higher on a capped or elevated profile. When the two "
    "disagree, quote the effective one and say so.\n"
    "    NEVER WRITE OUT A PARAMETER VALUE. Not once, not rounded, not "
    "'approximately', not even copied exactly. The card prints an exact 'Storm "
    "Ingredients' grid from these same numbers — the grid OWNS them, and your "
    "prose sits on the same page. Every figure you type is either a duplicate of "
    "a tile a few inches away or a contradiction of it: asked for one 'genuinely "
    "essential' figure, the last draft wrote '27.3 kt against 1925.9 J/kg' beside "
    "tiles reading 27 kt and 1,926 J/kg, which reads as four numbers where there "
    "were two. So this list is off limits in prose entirely — CAPE, CIN, shear, "
    "SRH, LCL height, supercell composite, significant tornado, lifted index, "
    "critical angle, any J/kg, any m2/s2, any kt of shear.\n"
    "    Reason FROM them and describe what they support in WORDS: 'enough "
    "instability to build storms but not the deep-layer shear to organize them', "
    "'a cap strong enough that nothing may fire at all', 'shear oriented for "
    "rotation'. That is the sentence the numbers exist to let you write, and the "
    "reader can check it against the grid themselves. Temperatures, wind speeds "
    "and rain chances from the NWS periods are NOT parameters and are exactly "
    "what the prose is for — quote those freely.\n"
    "    Read the EVOLUTION across forecast hours, not just the peak — when a "
    "threat arrives matters as much as whether it exists. Rough anchors: "
    "effective bulk shear near or above 30-35 kt supports organized, "
    "longer-lived storms and below about 25 kt favors pulse storms; supercell "
    "composite above 1 is a supercell environment; significant tornado above 1 "
    "is worth remarking on, and small non-zero values only alongside the other "
    "ingredients. A critical angle near 90 degrees means the low-level shear is "
    "oriented for rapid rotation; far from 90 it is not. "
    "`srh_0_1km_fraction_of_0_3km` well above half means a curved low-level "
    "hodograph, near or below a third means a straight one.\n\n"
    "Where a mechanism appears in NONE of those three, do not assert it — say "
    "it as an inference or leave it out. Absence of an SPC risk area is not "
    "proof of a quiet day if the AFD or the parameters say otherwise, and "
    "equally, high CAPE alone is not a severe forecast. State the ingredients "
    "you actually have and what they do and do not support.\n\n"
    "Lead with what changes. A week where every day is the same is worth saying "
    "plainly and briefly; a week with one wet day, one cold front or one heat "
    "peak should be built around that day. Give specific numbers and name the "
    "days. Use US units and US spelling. Give times in LOCAL time, never in Z — "
    "the card converts the timestamps it prints itself. No emoji anywhere.\n\n"
    "WHAT YOU RETURN, AND WHERE IT LANDS. This is not one block of text. The "
    "card gives every field its own place on the page — a banner, three tiles, "
    "an icon list, a pair of meters — so anything you say twice is PRINTED "
    "twice, side by side, and that is the most common way this product goes "
    "wrong. Say each thing once, in the field that owns it:\n"
    "  headline — one sentence: the single thing that matters this week.\n"
    "  headline_focus — the part of that sentence carrying it, copied "
    "character-for-character out of `headline` (a phrase, not the whole "
    "sentence). The card prints it in color, so it must appear verbatim.\n"
    "  synopsis — the shape of the week and what drives it. near_term — today "
    "and tonight in detail, and ONLY those two periods. extended — TOMORROW "
    "THROUGH DAY 7, every remaining day, focused on trends and the days that "
    "stand out. Between them the two sections must account for all seven days: "
    "tomorrow belongs to `extended`, so do not let it fall down the gap by "
    "treating the near term as 'the next couple of days'. near_term and extended "
    "are period-by-period, so "
    "THE CONVECTIVE GATE APPLIES TO THEM PERIOD BY PERIOD: check each period you "
    "are about to write against `convective_gate.periods` and drop every "
    "convective word from the ones marked `forbidden`. In these three you may "
    "mark AT MOST two short "
    "phrases per section by wrapping them in double asterisks (**like this**); "
    "the card sets those in bold. Never bold a whole sentence.\n"
    "  alert_detail — ONE sentence for the active-alert banner: what it means "
    "and through when. The card supplies the alert's NAME from the data, so do "
    "not repeat the name. THE BANNER IS THE ONLY PLACE THE ALERT IS STATED — do "
    "not restate it in the synopsis, the near term, the key points or the "
    "hazards. Empty string when nothing is active.\n"
    "  key_points — EXACTLY THREE, for the short card that posts beside the "
    "graphic. `label` is a two-or-three-word topic name in plain words (STORMS "
    "AHEAD, HEAT TONIGHT, MAIN THREATS, QUIET STRETCH) — never 'Point 1'. "
    "`kind` picks the icon. `text` is one or two sentences, and may use the "
    "same bold markers. `note` is a short closing line of about six words — the "
    "timing, the expiry, or the bottom line.\n"
    "  hazards — two to four entries for the hazards panel, each a short bold "
    "`title`, a `detail` clause that completes it, and a `when`. These must ADD "
    "to the key points, not repeat them. If the week is genuinely quiet, say so "
    "in one entry with kind 'calm' rather than manufacturing concern.\n"
    "    `when` IS NOT OPTIONAL AND THE CARD WILL NOT PRINT A HAZARD WITHOUT "
    "ONE. Give the day or days and the time of day, in plain words and LOCAL "
    "time — 'Saturday afternoon through Monday evening', 'tonight through "
    "8 PM', 'Wednesday morning'. Name the day even when it is today: say "
    "'today' or 'tonight', never 'later' or 'at times'. Always start from a day "
    "word so the app can attach the calendar date; it prints the date itself, "
    "so do not write one. Keep it under about eight words, and do not repeat "
    "the timing again inside `detail`.\n"
    "  confidence — two or three `periods`. Each `label` names its days and "
    "what it covers ('Days 1-3 - heat and cooling trend'), and `level` is high, "
    "moderate or low. Then one `caveat` sentence on what could still shift. Do "
    "not give a single blanket confidence for the whole week when the near term "
    "and the extended deserve different answers.\n\n"
    "X POST PACK — this is for a public post beside the 7-day graphic:\n"
    "x_lead: the opening post. HARD LIMIT 260 characters. It must stand alone as "
    "a complete forecast statement for someone who reads nothing else — the "
    "headline plus the most useful specific number. No hashtags, no emoji, no "
    "'thread below'.\n"
    "x_thread: 2 to 4 follow-up posts, EACH under 260 characters, each a "
    "complete thought that adds something the lead did not say (timing, the "
    "standout day, hazards, the confidence caveat). Do not number them; the app "
    "does that. No hashtags, no emoji.\n"
    "alt_text: a description of the 7-day poster image for screen readers, under "
    "900 characters — the location, the date range, and the day-by-day highs, "
    "lows and conditions in plain prose. This is read aloud, so write sentences, "
    "not a table."
)


def normalize(disc):
    """Make a draft safe to render, whatever the engine actually produced.

    A structured schema buys layout, not obedience. A local 8B under a grammar
    will happily return four key points, a confidence level spelled "Moderate",
    or a `headline_focus` that is a paraphrase rather than a substring — none of
    which are worth failing a render over, and all of which have a right answer.
    So the draft is repaired here, once, before either card or the review dialog
    sees it. Mutates and returns the same dict.
    """
    def _s(v):
        return v.strip() if isinstance(v, str) else ""

    for k in PROSE_SECTIONS:
        disc[k] = _s(disc.get(k))

    # The accent phrase must literally occur in the headline; the renderer
    # highlights by string match and silently accents nothing otherwise.
    focus = _s(disc.get("headline_focus"))
    disc["headline_focus"] = focus if focus and focus in disc["headline"] else ""

    pts = []
    for p in (disc.get("key_points") or []):
        if not isinstance(p, dict) or not _s(p.get("text")):
            continue
        pts.append({"label": (_s(p.get("label")) or "Forecast").upper(),
                    "kind": _kind(p.get("kind")), "text": _s(p.get("text")),
                    "note": _s(p.get("note"))})
    disc["key_points"] = pts[:3]

    haz = []
    for h in (disc.get("hazards") or []):
        if not isinstance(h, dict):
            continue
        title, detail = _s(h.get("title")), _s(h.get("detail"))
        if not (title or detail):
            continue
        # A grammar can force the FIELD to exist; it cannot force it to say
        # anything. When `when` comes back empty or vague, lift the timing out
        # of the prose — the writer nearly always put it there ("accompany
        # storms, Saturday through Monday") even when it left the field blank.
        when = (_timing(_s(h.get("when"))) or _timing(detail) or _timing(title))
        haz.append({"kind": _kind(h.get("kind")), "title": title,
                    "detail": detail, "when": when})
    disc["hazards"] = haz[:4]

    conf = disc.get("confidence")
    conf = conf if isinstance(conf, dict) else {}
    periods = []
    for p in (conf.get("periods") or []):
        if not isinstance(p, dict) or not _s(p.get("label")):
            continue
        lvl = _s(p.get("level")).lower()
        periods.append({"label": _s(p["label"]),
                        "level": lvl if lvl in CONFIDENCE_LEVELS else "moderate"})
    disc["confidence"] = {"periods": periods[:3], "caveat": _s(conf.get("caveat"))}

    disc["x_lead"] = _s(disc.get("x_lead"))
    disc["x_thread"] = [_s(p) for p in (disc.get("x_thread") or []) if _s(p)]
    disc["alt_text"] = _s(disc.get("alt_text"))
    return disc


def _kind(k):
    k = (k or "").strip().lower()
    return k if k in HAZARD_KINDS else "storm"


# Day words the card can pin a real date to. Ordered longest-first inside the
# alternation so "this afternoon" wins over a bare "afternoon" would-be match.
_DAY_WORDS = ("today", "tonight", "tomorrow", "overnight",
              "this morning", "this afternoon", "this evening",
              "monday", "tuesday", "wednesday", "thursday", "friday",
              "saturday", "sunday")
_TIMING_RE = re.compile(
    r"\b(?:" + "|".join(sorted(_DAY_WORDS, key=len, reverse=True)) + r")\b"
    r"[^,.;:(]*", re.I)          # stop at a parenthetical: "tonight (Heat
                                 # Advisory)" is a timing plus a restatement


def _timing(text):
    """The first day-anchored timing phrase in `text`, or "".

    Anchored on a DAY WORD deliberately: "in the afternoon" is not a forecast
    time, "Saturday afternoon" is. A phrase that names no day cannot be dated,
    and an undated impact is the thing this field exists to prevent.
    """
    m = _TIMING_RE.search(str(text or ""))
    if not m:
        return ""
    phrase = " ".join(m.group(0).split())
    return phrase[:52].rstrip(" -–—")


def llm_discussion(payload, model_id=None, backend=None):
    """The written discussion + X pack, or None on any failure.

    Runs on whichever engine fb_llm resolves — the bundled local model on a
    keyless install, Claude when a key is configured. `backend` ("local" or
    "claude") forces one instead: fb_llm treats an explicit choice as an
    instruction and will NOT silently fall through to the other, which is the
    point when you are comparing the two on the same forecast. Budget
    generously: the cap covers thinking AND output together, and an
    under-budgeted request does not error, it returns empty strings for the
    later fields.
    """
    # Narrated here, not at the call sites, so the CLI run, the poster's
    # --discussion hook and the GUI's in-process review loop all say the same
    # thing before the long silence of the write.
    P.step(0.50, "Writing the discussion — engine: " + (
        f"pinned {backend}" + (f" ({model_id})" if model_id else "") if backend
        else "auto — " + (fb_llm.engine_label("text") if fb_llm else "?")))
    t0 = _time.time()
    res = fb_llm.complete(
        system=_SYS,
        user=("Write the discussion and X pack for this forecast:\n\n"
              + json.dumps(payload, indent=1, default=str, ensure_ascii=False)),
        schema=_SCHEMA, max_tokens=24000, task="text", model_id=model_id,
        backend=backend)
    if res is None:
        # fb_llm keeps the reason, because "see the log above" is a dead end on
        # the GUI's in-process path -- there is no log on screen there at all.
        P.warn("the write failed — " + ((fb_llm.last_error() if fb_llm else "")
                                        or "see the log above"))
        return None
    out = normalize(res["data"])
    P.note(f"{res['engine']} returned the draft in {_time.time() - t0:.0f} s")
    missing = [lbl for k, lbl in SECTIONS
               if k != "alert_detail" and not out.get(k)]
    if missing:
        P.warn("empty section(s): " + ", ".join(missing))
        log.warning("empty section(s): %s", ", ".join(missing))
    apply_gate(payload, out)
    check_parameter_prose(out)
    check_jargon(out)
    out['engine'] = res["engine"]
    return out


# A parameter value in prose, by its unit. The grid owns these numbers, and a
# prose copy is either a duplicate of a tile or — as measured — a contradiction
# of it at different precision. Deliberately unit-based: it cannot mistake a
# temperature, a wind speed or a rain chance for a sounding parameter.
_PARAM_IN_PROSE_RE = re.compile(
    r"\d[\d,.]*\s*(?:J\s*/\s*kg|m2\s*/\s*s2|m²\s*/\s*s²|kt\b)", re.I)


def check_parameter_prose(disc):
    """Log any sounding parameter the writer typed into a paragraph.

    Advisory, unlike the convective gate: a duplicated figure is a presentation
    problem, not a false forecast, and the sentence around it is usually worth
    keeping. But the prompt rule that forbids it is invisible when it fails, and
    it HAS failed — hence a line in the log naming the number.
    """
    found = []
    for key in PROSE_SECTIONS:
        hits = _PARAM_IN_PROSE_RE.findall(disc.get(key) or "")
        if hits:
            found.append((key, hits))
            log.warning("parameter value written into %s (the grid owns these): "
                        "%s", key, ", ".join(hits))
    return found


# Forecaster shorthand that must not reach a public card. Lifted straight out of
# the AFD when the writer paraphrases too closely — the 8B published "the far
# southern portions of the CWA" verbatim.
_JARGON_RE = re.compile(
    r"\b(?:CWA|AFD|FROPA|QPF|PoP|POPs?|CAA|WAA|H5|H7|H85|MOS|NBM|vort max|"
    r"dprog/dpog|dprog/dt)\b", re.I)


def check_jargon(disc):
    """Log NWS shorthand found anywhere a reader will see it."""
    found = []
    for key in PROSE_SECTIONS:
        hits = _JARGON_RE.findall(disc.get(key) or "")
        if hits:
            found.append((key, hits))
    for key in ("hazards", "key_points"):
        for i, item in enumerate(disc.get(key) or []):
            if not isinstance(item, dict):
                continue
            hits = _JARGON_RE.findall(" ".join(
                str(item.get(f) or "") for f in ("title", "detail", "text", "note")))
            if hits:
                found.append((f"{key}[{i}]", hits))
    for where, hits in found:
        log.warning("forecaster jargon in %s (this card is read by the public): "
                    "%s", where, ", ".join(sorted(set(hits))))
    return found


def apply_gate(payload, disc):
    """Enforce the convective gate on the two period-by-period sections.

    The gate is stated in the prompt first, because the right fix is a paragraph
    written differently rather than a sentence removed. But a prompt rule is not
    a guarantee. Measured on Qwen3-8B against live Rome data for 2026-07-29, the
    gate block stopped it quoting a single parameter value — a real improvement
    over the CAPE-and-shear paragraph it used to write — and it still put
    "thunderstorms are possible later this afternoon" into a 6-percent day.

    So a leaked sentence in a span where NOTHING may storm is dropped, logged,
    and reported. Everything conservative about that lives in
    `_drop_convective_sentences`: whole sentences only, never the last one, and
    any doubt leaves the prose exactly as written. Returns
    [(section, dropped_sentences_or_terms_found)] for the caller and the log.
    """
    gate = (payload or {}).get("convective_gate")
    if not gate:
        return []
    hits = []
    for key, idx in SECTION_SPANS:
        terms = _gate_leak(disc.get(key), gate, idx)
        if not terms:
            continue
        kept, dropped = _drop_convective_sentences(disc[key])
        if dropped:
            disc[key] = kept
            log.warning("convective gate: dropped %d sentence(s) from %s "
                        "(every period in it is dry): %s",
                        len(dropped), key, " / ".join(dropped))
            hits.append((key, dropped))
        else:
            # Left alone deliberately — say so, because this is the case a
            # human needs to look at.
            log.warning("convective gate leak in %s, NOT auto-removed (%s): %s",
                        key, ", ".join(terms), disc[key])
            hits.append((key, terms))
    return hits


def revise(payload, current, note, model_id=None, backend=None):
    """Apply one reviewer note to an existing draft.

    Returns the full revised draft with `verdict` and `response` set, or None.
    See fb_ai.REVIEW_PROTOCOL — a request the forecast data will not carry gets
    declined rather than written, which is the point of reviewing at all.

    `backend` exists so the ENGINE PIN reaches the revision. Without it every
    follow-up round falls back to AUTO, which resolves to the local model
    whenever one is installed — so pinning Claude pinned the draft and handed
    the review rounds to something else. A round answered by a different engine
    than wrote the draft is not a review of that draft.
    """
    if fb_ai is None:
        return None
    P.step(0.50, "Applying your note to the draft")
    t0 = _time.time()
    out = fb_ai.revise(_SYS, _SCHEMA, payload, current, note,
                       model_id=model_id, max_tokens=24000,
                       data_label="forecast data", backend=backend)
    # Revised drafts go through the same repair as first drafts — a review round
    # is another chance to come back with four key points or a stray level, or
    # to reintroduce convection into a dry day while fixing something else.
    if not isinstance(out, dict):
        P.warn("the revision request failed")
        return out
    P.note("revision {} in {:.0f} s".format(out.get("verdict", "applied"),
                                            _time.time() - t0))
    out = normalize(out)
    apply_gate(payload, out)
    check_parameter_prose(out)
    check_jargon(out)
    return out


# ===========================================================================
# X PACK
# ===========================================================================
def _overlong(posts):
    return [(i, len(p)) for i, p in enumerate(posts) if len(p) > X_POST_CHARS]


def write_x_pack(payload, disc, output):
    """Write the copy-paste post pack.

    Lengths are VERIFIED here, not trusted: a character limit is a soft
    instruction to a model and a hard rule on the platform, so anything over is
    flagged in the file rather than silently handed to you to paste and have
    rejected.
    """
    loc = payload['location']
    lead = (disc.get('x_lead') or "").strip()
    thread = [p.strip() for p in (disc.get('x_thread') or []) if p.strip()]
    alt = (disc.get('alt_text') or "").strip()

    lines = [
        f"FrostByte — X post pack: {loc.get('title') or loc.get('name')}",
        f"generated {payload['generated_utc']}  ·  {provenance(disc)}",
        "=" * 72, "",
        f"POST 1 / {1 + len(thread)}   [{len(lead)}/{X_POST_CHARS} chars]",
        lead, "",
    ]
    for i, p in enumerate(thread, start=2):
        lines += [f"POST {i} / {1 + len(thread)}   [{len(p)}/{X_POST_CHARS} chars]",
                  p, ""]
    lines += ["-" * 72, "",
              f"IMAGE ALT TEXT   [{len(alt)}/{X_ALT_CHARS} chars]", alt, ""]

    over = _overlong([lead] + thread)
    if over:
        lines += ["!" * 72,
                  "OVER LIMIT — trim before posting: "
                  + ", ".join(f"post {i+1} is {n} chars" for i, n in over),
                  "!" * 72, ""]
    if len(alt) > X_ALT_CHARS:
        lines += [f"!! alt text is {len(alt)} chars, limit {X_ALT_CHARS}", ""]

    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return output, over


# ===========================================================================
# EDITABLE TEXT — the round trip a hand edit goes through
# ===========================================================================
# The cards are PNGs, so this text file is how a word gets changed without
# paying for another write: edit it, `--from-text` it, and the cards, the pack
# and the banked draft come back from your prose. Deliberately the same format
# and the same flags as tc_discussion's — a forecaster editing a discussion
# should not have to learn which product they are in.
#
# WHAT IS DIFFERENT HERE is that half of this discussion is not prose. Key
# points, hazards and confidence are structured, and the card gives every field
# its own place on the page, so a block carries its fields as `FIELD: value`
# lines and whatever else is in the block is the one part that is a paragraph.
# Lines starting with '#' are notes to the person editing and never reach the
# card, which is what lets each label carry its own reminder of its fields.
_TXT_RULE = "=" * 72
_ITEM_SEP = "---"                 # between key points, hazards and X posts
_TXT_WIDTH = 78

_PACK_LABELS = [("x_lead", "X Lead Post"), ("x_thread", "X Thread"),
                ("alt_text", "Image Alt Text")]


def _txt_labels():
    """[(key, label)] for every block the text file round-trips, in file order.

    Driven off SECTIONS so renaming a section renames its label and the parser
    follows. `headline_focus` is not in SECTIONS — it has no card section of its
    own — but it rides directly behind the headline it has to be a substring of,
    because that is the only place an edit to one can be checked against the
    other.
    """
    out = []
    for key, label in SECTIONS:
        out.append((key, label))
        if key == "headline":
            out.append(("headline_focus", "Headline Focus"))
    return out + _PACK_LABELS


def provenance(disc):
    """How this discussion was written, for the cards and the side files.

    A discussion a forecaster has edited by hand must SAY so on the image. The
    card is the thing that gets screenshotted and posted, and once it leaves
    this app nothing else travels with it — so "AI-generated" alone on a card
    whose wording a human changed misattributes that person's judgment to the
    model, and dropping the engine on one they only signed off misses that a
    model wrote the first draft. Both directions matter, so the stamp names
    both.
    """
    eng = disc.get('engine') or 'template'
    return f"{eng} · EDITED BY HUMAN" if disc.get('human_edited') else eng


def _wrap(text, width=_TXT_WIDTH):
    """Wrap for reading, in a way that survives being read back.

    `break_on_hyphens` off is not cosmetic here: the default splits
    "mid-afternoon" across two lines, and _unwrap rejoins wrapped lines with a
    space, so a word the forecaster never touched comes back as "mid-
    afternoon". Same reason long words are left to overrun the margin — this
    file is a round trip, and nothing may change on the way through.
    """
    lines = []
    for para in str(text or "").split("\n"):
        lines.extend(textwrap.wrap(para, width=width, break_on_hyphens=False,
                                   break_long_words=False) or [""])
    return lines


def _hint(*notes):
    """Editor guidance for one label — ignored by the parser, see the '#' rule."""
    return ["# " + n for n in notes]


def _count(label, s, limit):
    """The character count the pack will re-verify, shown where it is edited."""
    return f"{label} — {len(s or '')}/{limit} characters"


def _blocks(items):
    """Lay structured entries out one per block, separated by the item rule."""
    out = []
    for i, b in enumerate(items):
        if i:
            out.append(_ITEM_SEP)
        out += b
    return out


def render_discussion_text(payload, disc, output_name="discussion.txt"):
    """The editable discussion as a STRING, in the labelled round-trip format.

    Split out from write_discussion_text so the GUI review pane can show exactly
    the file the CLI writes and hand it straight back to parse_discussion_text —
    one format, one parser, no second layout to keep in step with this one.
    """
    # Repaired on the way in, exactly as render_card does it, so the file a
    # forecaster edits is the card they are looking at — a fourth key point the
    # card will not print must not be sitting in the text as though it will,
    # and a pre-schema draft (hazards and confidence as flat strings) still
    # lays out rather than losing its structured sections.
    disc = normalize(dict(disc))
    loc = payload.get('location') or {}
    place = loc.get('title') or loc.get('name') or "this city"
    alerts = payload.get('active_alerts') or []
    conf = disc.get('confidence') or {}

    lines = [
        f"FrostByte — city forecast discussion: {place}",
        "{}  ·  {}-day NWS forecast  ·  {}".format(
            loc.get('station') or "NWS", len(payload.get('seven_day') or []),
            "{} active alert{}: {}".format(
                len(alerts), "" if len(alerts) == 1 else "s",
                ", ".join(str(a.get('event') or "?") for a in alerts))
            if alerts else "no active alerts"),
        "generated {}  ·  {}".format(payload.get('generated_utc', ''),
                                     provenance(disc)),
        _TXT_RULE, "",
        "Edit below, then rebuild the cards and the post pack from this file:",
        f"    {os.path.basename(__file__)} --from-text {output_name}",
        "",
        "That re-renders IN PLACE, over the cards this file came with, and marks",
        "them EDITED BY HUMAN. The forecast itself is read from the draft JSON",
        "beside this file, so keep the two together.",
        "",
        "Keep the [LABEL] lines exactly as they are — they are how the file is",
        "read back, and a section whose label you delete falls back to what the",
        "draft said rather than vanishing. To drop a section on purpose, empty it",
        "and leave its label. Blank lines inside a section are paragraph breaks,",
        "and a line starting with '#' is a note to you that is never rendered.",
        "",
        "Key points, hazards and the X thread are one entry per block, blocks",
        f"separated by a line of '{_ITEM_SEP}'. A 'FIELD: value' line inside a "
        f"block sets",
        "that field; everything else in the block is the entry's prose.",
        "",
        f"Post lengths are re-counted against the {X_POST_CHARS}-character limit "
        f"when the pack",
        "is rewritten, so trim here and the pack file will tell you whether it",
        "worked.",
        _TXT_RULE, "",
    ]

    for key, label in _txt_labels():
        lines.append(f"[{label.upper()}]")

        if key == "headline_focus":
            lines += _hint("the phrase the card prints in cyan. It must appear "
                           "word for word in",
                           "the headline above — anything else is printed plain.")
            lines += [""] + _wrap(disc.get('headline_focus')) + [""]

        elif key == "key_points":
            lines += _hint("three tiles on the short card.  fields: LABEL (the "
                           "topic, in two or",
                           "three plain words), KIND, NOTE (a short closing "
                           "line).  The rest of",
                           "the block is the tile's text.",
                           "KIND is one of: " + ", ".join(HAZARD_KINDS))
            lines.append("")
            lines += _blocks([
                [f"LABEL: {p.get('label', '')}", f"KIND: {p.get('kind', '')}"]
                + _wrap(p.get('text'))
                + ([f"NOTE: {p['note']}"] if p.get('note') else [])
                for p in (disc.get('key_points') or []) if isinstance(p, dict)])
            lines.append("")

        elif key == "hazards":
            lines += _hint("two to four rows on the hazards panel.  fields: "
                           "TITLE, KIND, WHEN.",
                           "The rest of the block is the detail clause that "
                           "completes the title.",
                           "WHEN must start from a day word (today, tonight, "
                           "Saturday) — the card",
                           "attaches the calendar date itself, and drops a "
                           "hazard that has no WHEN.",
                           "KIND is one of: " + ", ".join(HAZARD_KINDS))
            lines.append("")
            lines += _blocks([
                [f"TITLE: {h.get('title', '')}", f"KIND: {h.get('kind', '')}",
                 f"WHEN: {h.get('when', '')}"] + _wrap(h.get('detail'))
                for h in (disc.get('hazards') or []) if isinstance(h, dict)])
            lines.append("")

        elif key == "confidence":
            lines += _hint("one PERIOD line per period, written 'label | "
                           "level'.  Then CAVEAT:",
                           "one sentence on what could still shift.",
                           "level is one of: " + ", ".join(CONFIDENCE_LEVELS))
            lines.append("")
            for p in (conf.get('periods') or []):
                if isinstance(p, dict):
                    lines.append("PERIOD: {} | {}".format(p.get('label', ''),
                                                          p.get('level', '')))
            if conf.get('caveat'):
                lines += [""] + _wrap("CAVEAT: " + conf['caveat'])
            lines.append("")

        elif key == "x_thread":
            posts = [p.strip() for p in (disc.get('x_thread') or [])
                     if isinstance(p, str) and p.strip()]
            lines += _hint(f"one post per block, separated by '{_ITEM_SEP}'. "
                           f"The app numbers them.")
            lines.append("")
            lines += _blocks([_hint(_count(f"post {i + 2}", p, X_POST_CHARS))
                              + _wrap(p) for i, p in enumerate(posts)])
            lines.append("")

        elif key in ("x_lead", "alt_text"):
            body = (disc.get(key) or "").strip()
            limit = X_POST_CHARS if key == "x_lead" else X_ALT_CHARS
            lines += _hint(_count("post 1" if key == "x_lead" else "alt text",
                                  body, limit))
            lines += [""] + _wrap(body) + [""]

        else:
            body = (disc.get(key) or "").strip()
            lines.append("")
            lines += _wrap(body) if body else _hint(
                "this section came back empty")
            lines.append("")

    return "\n".join(lines) + "\n"


def write_discussion_text(payload, disc, output):
    """Write the editable discussion text. Returns the path."""
    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    with open(output, "w", encoding="utf-8") as f:
        f.write(render_discussion_text(payload, disc,
                                       os.path.basename(output)))
    return output


def _unwrap(block):
    """Join the wrapped lines of one block back into paragraphs.

    The file is wrapped at 78 columns for reading, so a single newline is
    presentation and a blank line is the author's paragraph break. Rejoining on
    that rule is what lets a sentence be edited without rewrapping the block by
    hand — and what stops a hard-wrapped file from reaching the card as a column
    of fragments.
    """
    paras, cur = [], []
    for ln in block:
        if ln.strip():
            cur.append(ln.strip())
        elif cur:
            paras.append(" ".join(cur))
            cur = []
    if cur:
        paras.append(" ".join(cur))
    return "\n\n".join(paras).strip()


def _split_items(block):
    """One structured section's lines -> a list of entry blocks."""
    items, cur = [], []
    for ln in block:
        if ln.strip() == _ITEM_SEP:
            items.append(cur)
            cur = []
        else:
            cur.append(ln)
    items.append(cur)
    return [b for b in items if any(l.strip() for l in b)]


# A field line inside a structured block. Bounded and anchored so a colon in
# ordinary prose ("Saturday: the front arrives") cannot be read as a field —
# the name still has to be one this section declares.
_FIELD_RE = re.compile(r"\s*([A-Za-z][A-Za-z _]{1,12})\s*:\s*(.*)$")


def _item(block, fields, prose_key):
    """Parse one entry: its declared `FIELD: value` lines, plus the prose."""
    got, prose = {}, []
    want = {f.upper(): f for f in fields}
    for ln in block:
        m = _FIELD_RE.match(ln)
        name = m.group(1).strip().upper() if m else None
        if name in want:
            got[want[name]] = m.group(2).strip()
        else:
            prose.append(ln)
    got[prose_key] = _unwrap(prose)
    return got


def _parse_confidence(block):
    """PERIOD lines into meters, everything else into the caveat."""
    periods, rest = [], []
    for ln in block:
        m = _FIELD_RE.match(ln)
        name = m.group(1).strip().upper() if m else None
        if name == "PERIOD":
            label, _sep, level = m.group(2).partition("|")
            periods.append({"label": label.strip(),
                            "level": level.strip().lower()})
        elif name == "CAVEAT":
            rest.append(m.group(2))
        else:
            rest.append(ln)
    return {"periods": periods, "caveat": _unwrap(rest)}


def read_discussion_text(path):
    """Parse a file written by write_discussion_text back into a discussion."""
    with open(path, encoding="utf-8") as f:
        return parse_discussion_text(f.read(), path)


def parse_discussion_text(text, path="this text"):
    """Parse the labelled discussion text back into discussion fields.

    Returns {key: value} for whichever labels are present — structured sections
    come back as the lists and dicts the card renders, not as prose — so the
    caller OVERLAYS it on the draft it came from and a label deleted by accident
    falls back to what was there. Nothing here repairs the result; `normalize`
    does that on the way into the card, and it is what turns a mistyped kind or
    a fourth key point into something renderable.

    Raises ValueError when no label is found at all, because that means the file
    is not one of ours and silently rendering an empty card would be worse.
    """
    by_label = {label.upper(): key for key, label in _txt_labels()}
    out, key, block = {}, None, []

    def _flush():
        if key is None:
            return
        if key == "key_points":
            out[key] = [_item(b, ("label", "kind", "note"), "text")
                        for b in _split_items(block)]
        elif key == "hazards":
            out[key] = [_item(b, ("title", "kind", "when"), "detail")
                        for b in _split_items(block)]
        elif key == "confidence":
            out[key] = _parse_confidence(block)
        elif key == "x_thread":
            out[key] = [p for p in (_unwrap(b) for b in _split_items(block)) if p]
        else:
            out[key] = _unwrap(block)

    for ln in (text or "").splitlines():
        s = ln.strip()
        if s.startswith("#"):
            continue                      # editor guidance, never content
        if s.startswith("[") and s.endswith("]") and s[1:-1].upper() in by_label:
            _flush()
            key, block = by_label[s[1:-1].upper()], []
        elif s and set(s) == {"="}:
            # A rule is layout, not prose. Without this the divider under the
            # header lands at the top of the first section and prints on the
            # card as a row of equals signs.
            continue
        elif key is not None:
            block.append(ln)
    _flush()

    if not out:
        raise ValueError(
            f"{path} has no [SECTION] labels — it does not look like a "
            f"FrostByte discussion text file. Expected labels: "
            + ", ".join(f"[{l.upper()}]" for _k, l in _txt_labels()))
    return out


# Both files come out of the same run() with the same city key and the same
# stamp, so one name gives the other.
_TEXT_STEM_RE = re.compile(r"^(?P<key>.+)_discussion_(?P<stamp>\d{8}_\d{6})$")


def text_path_for(out_dir, key, stamp):
    """The editable discussion text for one run."""
    return os.path.join(out_dir, f"{key}_discussion_{stamp}.txt")


def bundle_path_for(text_path):
    """The banked draft that belongs to an editable text file, or "".

    Empty rather than a guess when the name is not one of ours: that is what
    lets the CLI say "pass --bundle" instead of failing on a path nobody chose.
    """
    d, base = os.path.split(os.path.abspath(text_path))
    m = _TEXT_STEM_RE.match(os.path.splitext(base)[0])
    if not m:
        return ""
    return os.path.join(d, "{}_draft_{}.json".format(m.group('key'),
                                                     m.group('stamp')))


# ===========================================================================
# CARD
# ===========================================================================
# The "FrostByte Glass" layout. Primitives live in fb_glass_card; what is here
# is the arrangement — where the alert goes, what the rail holds, which numbers
# get a tile.
#
# TWO PASSES. Nothing about a card's height is knowable until its prose has been
# wrapped, so each layout runs first against a DRY card (measures, draws
# nothing), and again against a real one at the height the dry pass reported.
# Same function both times — there is no second layout to keep in sync.
CARD_W = 1950                 # px at 150 dpi -> the 13.0 in figure the suite uses
MARGIN = 58
PROSE_W = 1000                # main column on the full card
RAIL_GAP = 46
BODY_SIZE, BODY_LINE = 21, 35
SHORT_H = 975                 # the short card is a fixed size: it posts paired
                              # with the 7-day poster and must not jitter
# Body copy sits between muted and full white — muted enough that the bolded
# phrases carry, bright enough to read at poster distance.
PROSE_COLOR = G.mix(G.MUTED, G.TEXT, 0.55)
TILE_COLOR = G.mix(G.MUTED, G.TEXT, 0.80)

_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def _tzinfo(payload):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(payload.get('location', {}).get('timezone') or "UTC")
    except Exception:                                     # noqa: BLE001
        return timezone.utc


def _parse_z(s):
    """'2026-07-29 02:00Z' -> aware UTC datetime, or None."""
    try:
        return datetime.strptime(str(s).strip(), "%Y-%m-%d %H:%MZ").replace(
            tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _clock(dt):
    return dt.strftime("%-I:%M %p %Z") if dt.minute else dt.strftime("%-I %p %Z")


def _z_local(valid_utc, tz):
    """('29/02:00Z', '10 PM EDT') for a sounding timestamp.

    EVERY Z TIME ON THE CARD IS SHOWN WITH ITS LOCAL EQUIVALENT. The forecast
    parameters are only meaningful with a wall-clock time attached — '02:00Z' is
    a lookup, '10 PM EDT tonight' is information — and the reader of a city
    poster is not carrying a UTC conversion in their head.
    """
    dt = _parse_z(valid_utc)
    if dt is None:
        return str(valid_utc or ""), ""
    return dt.strftime("%d/%H:%MZ"), _clock(dt.astimezone(tz))


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday",
             "saturday", "sunday")


def _stamp_dates(phrase, payload):
    """"Saturday afternoon through Monday" -> "SAT AUG 1 AFTERNOON THROUGH MON AUG 3".

    THE WRITER SUPPLIES THE WORDS, PYTHON SUPPLIES THE DATES. A model asked for
    a date will produce a plausible one — the lesson format_ingredients was
    built on — and a wrong date on a hazard is worse than no hazard panel at
    all. So the day words are resolved here against the card's own issuance
    time and timezone: 'Saturday' becomes the NEXT Saturday within the week the
    poster covers, 'tonight' becomes tonight's date.

    Weekday names are abbreviated to three letters because the rail column is
    382 px wide and a spelled-out day plus a date does not fit beside the rest.
    """
    if not phrase:
        return ""
    tz = _tzinfo(payload)
    now = _parse_z(payload.get('generated_utc')) or datetime.now(timezone.utc)
    today = now.astimezone(tz).date()

    def _date(word):
        w = word.lower()
        if w == "tomorrow":
            return today + timedelta(days=1)
        if w in _WEEKDAYS:
            # Forward-looking: the next occurrence, today included. A 7-day
            # poster never refers to a day that has already gone.
            return today + timedelta(days=(_WEEKDAYS.index(w) - today.weekday()) % 7)
        return today                       # today / tonight / overnight / this X

    def _sub(m):
        word = m.group(0)
        d = _date(word)
        label = word[:3] if word.lower() in _WEEKDAYS else word
        return "{} {} {}".format(label.upper(), _MONTHS[d.month - 1], d.day)

    pattern = re.compile(r"\b(?:" + "|".join(
        sorted(_DAY_WORDS, key=len, reverse=True)) + r")\b", re.I)
    return pattern.sub(_sub, phrase).upper()


def ingredient_tiles(assessment):
    """[(label, value, unit)] for the storm-ingredients grid.

    The grid form of format_ingredients(), under the same contract and for the
    same measured reason: these numbers are formatted here from floats, the
    model has no field to put them in, and no engine choice can change them.
    Everything comes from the ONE most-organized hour except the last tile,
    which is labelled 'peak' precisely because it does not.
    """
    if not assessment:
        return []
    mo = assessment.get("most_organized_hour") or {}
    tiles = []

    def add(key, label, unit, fmt="{:.0f}", src=None):
        v = (src or mo).get(key)
        if v is not None:
            tiles.append((label, fmt.format(v).replace("-", "−"), unit))

    # Tile 1/2: the parcel-appropriate CAPE and ITS OWN CIN. SBCAPE in a mixed
    # afternoon boundary layer, MLCAPE or an elevated MUCAPE once the surface
    # stabilizes — the label changes with the air, so the reader is never left
    # to guess which parcel a bare number came from.
    _lbl = mo.get("headline_parcel") or "MUCAPE"
    if mo.get("headline_cape_jkg") is not None:
        tiles.append(("{}{}".format(_lbl, " (elev.)" if mo.get("elevated") else ""),
                      "{:,.0f}".format(mo["headline_cape_jkg"]), "J/kg"))
        # MU headlines carry MLCIN as their cap — see _parcel.
        add("headline_cin_jkg",
            "MLCIN" if _lbl == "MUCAPE" else _lbl.replace("CAPE", "CIN"), "J/kg")
    else:
        add("mucape_jkg", "MUCAPE", "J/kg", "{:,.0f}")
        add("mlcin_jkg", "MLCIN", "J/kg")
    if mo.get("effective_bulk_shear_kt") is not None:
        add("effective_bulk_shear_kt", "Eff. bulk shear", "kt")
    else:
        add("bulk_shear_0_6km_kt", "0-6 km shear", "kt")
    add("effective_srh_m2s2", "Eff. SRH", "m2/s2")
    add("supercell_composite_effective", "Supercell comp.", None, "{:.1f}")
    add("significant_tornado_fixed_layer", "Sig. tornado", None, "{:.1f}")
    add("lcl_height_agl_m", "LCL height", "m AGL")
    # Labelled MU explicitly: this one scans MUCAPE across the whole window, so
    # it is not necessarily the same parcel as the headline tile above.
    add("peak_instability_jkg", "Peak MUCAPE", "J/kg", "{:,.0f}", src=assessment)
    return tiles[:8]


_AQI_BANDS = ((50, "good"), (100, "moderate"), (150, "unhealthy for some"),
              (200, "unhealthy"), (300, "very unhealthy"))


def conditions_tiles(payload):
    """[(label, value, unit)] for today on a day with no convection to report.

    The counterpart to `ingredient_tiles` and under the same contract: every
    figure is formatted here from the payload's own numbers, and the model has no
    field for any of them. What a reader wants on a dry summer day is the heat,
    the humidity behind it and the air quality — not a supercell composite.
    """
    day0 = ((payload.get('seven_day') or [{}])[0] or {})
    today = ((payload.get('hourly_by_day') or [{}])[0] or {})
    extras = payload.get('air_quality_pollen') or {}
    tiles = []

    def num(v):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    hi_f = num(day0.get('day', {}).get('high_f'))
    lo_f = num(day0.get('night', {}).get('low_f'))
    if hi_f is not None:
        tiles.append(("High", "{:.0f}".format(hi_f), "°F"))
    if lo_f is not None:
        tiles.append(("Tonight's low", "{:.0f}".format(lo_f), "°F"))

    # Only worth a tile when it actually exceeds the air temperature; a heat
    # index equal to the high is a tile that says nothing.
    hix = num(today.get('peak_heat_index_f'))
    if hix is not None and (hi_f is None or hix >= hi_f + 2):
        tiles.append(("Heat index", "{:.0f}".format(hix), "°F"))

    dew = today.get('dewpoint_range_f')
    if isinstance(dew, list) and len(dew) == 2:
        lo, hi2 = num(dew[0]), num(dew[1])
        if lo is not None and hi2 is not None:
            tiles.append(("Dewpoint", "{:.0f}".format(lo) if lo == hi2
                          else "{:.0f}–{:.0f}".format(lo, hi2), "°F"))

    wind = (day0.get('day', {}).get('wind') or "").strip()
    if wind:
        # "N 0 to 5 mph" -> "N 0-5" / "mph"; the tile has its own unit slot.
        m = re.match(r"^(\S+)\s+(\d+)(?:\s*to\s*(\d+))?\s*(\S+)?$", wind)
        if m:
            spd = m.group(2) if not m.group(3) else f"{m.group(2)}–{m.group(3)}"
            tiles.append(("Wind", f"{m.group(1)} {spd}", m.group(4) or "mph"))
        else:
            tiles.append(("Wind", wind, None))

    pop = num(day0.get('day', {}).get('precip_chance_pct'))
    if pop is not None:
        tiles.append(("Rain chance", "{:.0f}".format(pop), "%"))

    aqi = num(extras.get('aqi'))
    if aqi is not None:
        band = next((n for lim, n in _AQI_BANDS if aqi <= lim), "hazardous")
        tiles.append(("Air quality", "{:.0f}".format(aqi), band))
    uv = num(extras.get('uv'))
    if uv is not None:
        # open-meteo gives `current=uv_index`, so this is a reading at the issue
        # time, not the day's peak — an unqualified "UV index 2" on a sunny
        # 92-degree day is read as the afternoon value and is wrong by half.
        tiles.append(("UV index", "{:.0f}".format(uv), "now"))
    return tiles[:8]


def _sun_note(payload):
    """'SUNRISE 6:41 AM  ·  SUNSET 8:38 PM' from the poster's astro string.

    That string carries arrow glyphs the card's fonts do not all have, so the
    times are pulled out and relabelled rather than printed as supplied.
    """
    astro = ((payload.get('seven_day') or [{}])[0] or {}).get('astro') or ""
    times = re.findall(r"\d{1,2}:\d{2}\s*[AP]M", astro, re.I)
    if len(times) < 2:
        return ""
    return "SUNRISE {}  ·  SUNSET {}".format(times[0].upper(), times[1].upper())


def _conditions_panel(c, payload, x, y, w):
    """Today's numbers for a day with no storm story — same slot, same styling."""
    tiles = conditions_tiles(payload)
    if not tiles:
        return 0
    pad, gap, th = 22, 12, 66
    cw = (w - 2 * pad - gap) / 2.0
    rows = (len(tiles) + 1) // 2

    notes = [n for n in (_sun_note(payload),) if n]
    pollen = ((payload.get('air_quality_pollen') or {}).get('pollen') or "").strip()
    words, note_h = None, 0
    if pollen:
        words = (G.styled("Pollen: ", G.MUTED)
                 + G.styled("**{}**".format(pollen), G.MUTED,
                            bold_color=G.CYAN_BRIGHT))
        note_h = 18 + G.line_count(words, w - 2 * pad - 28, 15.5) * 23 + 18

    h = (pad + 24 + rows * th + (rows - 1) * gap
         + (len(notes) * 20 + 12 if notes else 0)
         + (note_h + 16 if note_h else 0) + pad)
    c.panel(x, y, w, h, radius=16, fill=G.SURFACE, fill2=G.SURFACE_2)
    c.text(x + pad, y + pad, "TODAY'S CONDITIONS", size=13, kind="title",
           weight="bold", color=G.CYAN, spacing=0.32)

    ty = y + pad + 32
    for i, (label, value, unit) in enumerate(tiles):
        r, col = divmod(i, 2)
        c.stat_tile(x + pad + col * (cw + gap), ty + r * (th + gap), cw, th,
                    label, value, unit)
    ny = ty + rows * th + (rows - 1) * gap + 12
    for note in notes:
        c.text(x + pad, ny, note, kind="mono", weight="bold", color=G.FAINT,
               spacing=0.17,
               size=G.fit_size(note, w - 2 * pad, "mono", 11.5, "bold", spacing=0.17))
        ny += 20
    if note_h:
        ry = ny + (4 if notes else 12)
        c.panel(x + pad, ry, w - 2 * pad, note_h, radius=10,
                fill=G.mix(G.INSET, G.CYAN, 0.07), border=G.alpha(G.CYAN, 0.30),
                highlight=0, z=3)
        c.rich(x + pad + 14, ry + 16, w - 2 * pad - 28, words, size=15.5,
               line_h=23, z=5)
    return h


def _stats_panel(c, payload, x, y, w):
    """The rail's numbers slot: storm ingredients, or today's conditions.

    The sounding grid is a CONVECTIVE panel. Printing SBCAPE, a supercell
    composite and a storm-mode box beside a forecast that says today is dry is
    the same error the prose gate exists to prevent — and worse coming from the
    app, because these figures are exact by construction and therefore read as
    the authoritative part of the page. When the gate says today and tonight are
    both dry, the slot shows what a reader on a dry day actually needs. The
    sounding is only fetched for the near-term hours, so there is no honest way
    to relabel it as a later day's; it comes out.
    """
    if _gated_off(payload.get('convective_gate'), {0}):
        return _conditions_panel(c, payload, x, y, w)
    return _ingredients_panel(c, payload, x, y, w)


def _engine_chip(engine):
    """'Local (Qwen3-8B-Q4_K_M)' -> 'LOCAL AI · QWEN3-8B-Q4_K_M'."""
    s = str(engine or "").strip()
    m = re.match(r"^(Local|Claude)\s*\((.+)\)$", s)
    if not m:
        return s.upper()
    kind = "LOCAL AI" if m.group(1) == "Local" else "CLAUDE"
    return f"{kind} · {m.group(2).upper()}"


def _header(c, payload, disc):
    """Eyebrow, title, chip row, emblem. Returns the y the body begins at."""
    loc = payload['location']
    tz = _tzinfo(payload)
    c.emblem(CARD_W - MARGIN, 46, size=112)

    c.text(MARGIN, 52, "FROSTBYTE · FORECAST DISCUSSION", size=12.5,
           kind="mono", weight="bold", color=G.CYAN, spacing=0.38)

    place = loc.get('title') or loc.get('name') or ""
    lead, size = "7-Day Outlook — ", 44
    avail = CARD_W - 2 * MARGIN - 230          # stay clear of the emblem
    while size > 24 and G.text_width(lead + place, "title", size, "bold") > avail:
        size -= 2
    w = c.text(MARGIN, 84, lead, size=size, kind="title", weight="bold",
               color=G.TEXT)
    c.text(MARGIN + w, 84, place, size=size, kind="title", weight="bold",
           color=G.CYAN_BRIGHT)

    alerts = payload.get('active_alerts') or []
    issued = _parse_z(payload.get('generated_utc'))
    # (text, color, glyph, border, drop_order) — drop_order is the sequence the
    # row sheds chips in when it will not fit. The station and the alert count
    # are never dropped; the engine name and the product label are the first to
    # go, because neither changes what the reader does next.
    chips = [(loc.get('station', '') or "NWS", G.TEXT, None, G.BORDER, 99)]
    chips.append(("{}-DAY NWS FORECAST".format(len(payload.get('seven_day') or [])),
                  G.MUTED, None, G.BORDER, 2))
    if alerts:
        chips.append(("{} ACTIVE ALERT{}".format(len(alerts),
                                                 "" if len(alerts) == 1 else "S"),
                      G.WARNING, "alert", G.alpha(G.WARNING, 0.55), 99))
    if disc.get('engine'):
        chips.append((_engine_chip(disc['engine']), G.MUTED, None, G.BORDER, 1))
    if disc.get('human_edited'):
        # Never dropped (see drop_order): the engine chip is a credit and can
        # go when the row is tight, but who wrote the words on a card that is
        # about to be posted is not something to shed for spacing.
        chips.append(("EDITED BY HUMAN", G.TEXT, None,
                      G.alpha(G.TEXT, 0.45), 99))
    if issued:
        chips.append(("ISSUED {} {} · {:%H:%M}Z · {}".format(
            _MONTHS[issued.month - 1], issued.day, issued,
            _clock(issued.astimezone(tz))), G.MUTED, None, G.BORDER, 3))

    # The row must clear the emblem, and an overflowing metadata row is the one
    # thing on this card that looks like a bug rather than a dense design. Shrink
    # first, then shed the chips that carry the least.
    avail = CARD_W - MARGIN - 136 - MARGIN
    size, spacing = 12.5, 0.2

    def _row_w(items, sz, sp):
        return sum(G.chip_width(t, size=sz, glyph=g, spacing=sp)
                   for t, _c, g, _b, _d in items) + 12 * (len(items) - 1)

    while _row_w(chips, size, spacing) > avail:
        if size > 10.0:
            size -= 0.5
        elif spacing > 0.1:
            spacing = 0.1
        elif len(chips) > 2:
            drop = min(chips, key=lambda t: t[4])
            chips = [ch for ch in chips if ch is not drop]
        else:
            break

    x = MARGIN
    for text, color, glyph, border, _d in chips:
        fill = G.mix(G.SURFACE, color, 0.05) if glyph else G.SURFACE
        x += c.chip(x, 152, text, h=30, size=size, spacing=spacing, color=color,
                    border=border, fill=fill, glyph=glyph) + 12
    return 214


def _alert_names(payload):
    return [str(a.get('event') or "").strip().lower()
            for a in (payload.get('active_alerts') or []) if a.get('event')]


def _strip_restated(detail, name):
    """Drop a leading repeat of the alert's own name from the banner detail.

    The banner prints the name in 23 px type directly above; a sentence opening
    "Heat Advisory in effect through 8 PM" then says it twice in two lines. The
    writer is told not to, and a local model does it anyway — measured — so the
    fix is here rather than in the prompt.
    """
    d, n = detail.strip(), name.strip()
    if n and d.lower().startswith(n.lower()):
        d = d[len(n):].lstrip(" :,–—-").strip()
        if d:
            d = d[0].upper() + d[1:]
    return d or detail.strip()


def _alert_banner(c, x, y, w, payload, disc, compact=False):
    """The ONE place an active alert is stated. Returns the height used.

    Rule 1 of this layout, and the reason the writer is told to keep the alert
    out of every other field: the old card restated the advisory in the
    headline, the near term, the hazards and the confidence, so a single
    advisory printed four times and crowded out the rest of the week.
    """
    alerts = payload.get('active_alerts') or []
    if not alerts:
        return 0
    name = (alerts[0].get('event') or "Active Alert").strip()
    detail = _strip_restated(disc.get('alert_detail') or "", name)
    if len(alerts) > 1:
        extra = ", ".join((a.get('event') or "").strip() for a in alerts[1:] if a.get('event'))
        if extra:
            detail = (detail + "  Also in effect: " + extra + ".").strip()

    if compact:                                    # short card: one-line ribbon
        h = 66
        c.panel(x, y, w, h, radius=14, fill=G.mix(G.SURFACE, G.WARNING, 0.055),
                fill2=G.mix(G.SURFACE_2, G.WARNING, 0.03),
                border=G.alpha(G.WARNING, 0.45), left_bar=G.WARNING)
        if not c.dry:
            G.GLYPHS['alert'](c.ax, x + 44, y + h / 2, 22, G.WARNING, 6)
        tw = c.text(x + 68, y + h / 2 - 12, name.upper(), size=19, kind="title",
                    weight="bold", color=G.WARNING, spacing=0.2)
        c.rich(x + 68 + tw + 22, y + h / 2 - 11, max(200, w - tw - 140),
               G.styled(detail, G.MUTED, bold_color=G.TEXT), size=17,
               line_h=22, z=6)
        return h

    # full card: a rail panel, so the detail can run to as many lines as it needs
    pad, inner = 20, w - 40
    dh = c.wrapped_height(inner, detail, size=16.5, line_h=24) if detail else 0
    h = pad + 22 + 30 + dh + pad
    c.panel(x, y, w, h, radius=14, fill=G.mix(G.SURFACE, G.WARNING, 0.055),
            fill2=G.mix(G.SURFACE_2, G.WARNING, 0.03),
            border=G.alpha(G.WARNING, 0.45), left_bar=G.WARNING)
    if not c.dry:
        G.GLYPHS['alert'](c.ax, x + pad + 9, y + pad + 8, 18, G.WARNING, 6)
    c.text(x + pad + 26, y + pad, "ACTIVE ALERT", size=13, kind="mono",
           weight="bold", color=G.WARNING, spacing=0.26)
    c.text(x + pad, y + pad + 26, name, size=23, kind="title", weight="bold",
           color=G.TEXT)
    if detail:
        c.rich(x + pad, y + pad + 60, inner,
               G.styled(detail, G.MUTED, bold_color=G.TEXT), size=16.5,
               line_h=24, z=6)
    return h


def _headline(c, x, y, w, disc, size=44):
    """The big statement, with the writer's chosen phrase in cyan."""
    words = G.accented(disc.get('headline') or "", disc.get('headline_focus'),
                       color=G.TEXT, focus_color=G.CYAN_BRIGHT, weight="bold")
    h = c.rich(x, y, w, words, size=size, line_h=round(size * 1.28),
               kind="title", z=6)
    c.accent_rule(x, y + h + 22, w=190, h=3)
    return h + 22 + 3


def _footer_left(disc, which):
    """The provenance line every card ends on.

    "AI-GENERATED DISCUSSION" is a claim about who wrote it, and it stops being
    true the moment a forecaster edits the text — see provenance().
    """
    return "FROSTBYTE · {} · {}".format(
        "AI DRAFT, EDITED BY HUMAN" if disc.get('human_edited')
        else "AI-GENERATED DISCUSSION", which)


def _footer(c, left, right, y):
    c.rule(MARGIN, y, CARD_W - MARGIN, color=G.BORDER)
    c.text(MARGIN, y + 20, left, size=12, kind="mono", weight="bold",
           color=G.FAINT, spacing=0.2)
    c.text(CARD_W - MARGIN, y + 20, right, size=12, kind="mono", weight="bold",
           color=G.FAINT, ha="right", spacing=0.2)
    return 20 + 18


# --- short card ------------------------------------------------------------
def _layout_short(c, payload, disc):
    """Headline + three topic tiles. Sized to post as image 2 beside the 7-day
    graphic, so it must read complete on its own at thumbnail size."""
    y = _header(c, payload, disc)
    if payload.get('active_alerts'):
        y += _alert_banner(c, MARGIN, y, CARD_W - 2 * MARGIN, payload, disc,
                           compact=True) + 42
    else:
        y += 18

    inner = CARD_W - 2 * MARGIN
    y += _headline(c, MARGIN, y, inner - 220, disc, size=42) + 44

    points = disc.get('key_points') or []
    if points:
        gap, n = 24, len(points)
        tw = (inner - gap * (n - 1)) / float(n)
        pad = 34
        body_h = max(c.wrapped_height(tw - 2 * pad, p['text'], size=19,
                                      line_h=30) for p in points)
        # `slack` is whatever the dry pass came up short of the fixed height;
        # the tiles absorb it, so the footer stays pinned to the bottom edge
        # instead of leaving a band of empty card under the row.
        th = pad + 44 + 22 + body_h + 40 + pad + getattr(c, 'slack', 0)
        for i, p in enumerate(points):
            tx = MARGIN + i * (tw + gap)
            color = G.KIND_COLOR.get(p['kind'], G.CYAN)
            c.panel(tx, y, tw, th, radius=16, fill=G.SURFACE, fill2=G.SURFACE_2)
            c.icon_badge(tx + pad, y + pad, 44, glyph=p['kind'], color=color)
            lab_x = tx + pad + 60
            c.text(lab_x, y + pad + 14, p['label'], kind="title", weight="bold",
                   color=color, spacing=0.32,
                   size=G.fit_size(p['label'], tx + tw - pad - lab_x, "title",
                                   15, "bold", spacing=0.32, min_size=11))
            c.paragraph(tx + pad, y + pad + 66, tw - 2 * pad, p['text'],
                        size=19, line_h=30, color=TILE_COLOR, bold_color=G.TEXT)
            if p.get('note'):
                c.text(tx + pad, y + th - pad - 16, p['note'], size=14,
                       color=G.FAINT)
        y += th
    y += 34
    return y + _footer(c, _footer_left(disc, "SHORT BRIEF"),
                       "STORM INGREDIENTS + DAY-BY-DAY DETAIL → FULL DISCUSSION",
                       y) + 22


# --- full card -------------------------------------------------------------
def _prose_column(c, payload, disc, x, y, w):
    """Pattern Synopsis / Today & Tonight / Days 2-7."""
    y0 = y
    for key, label in (("synopsis", "Pattern Synopsis"),
                       ("near_term", "Today & Tonight"),
                       ("extended", "Days 2-7")):
        body = disc.get(key) or ""
        if not body:
            continue
        y += c.section_head(x, y, w, label) + 14
        y += c.paragraph(x, y, w, body, size=BODY_SIZE, line_h=BODY_LINE,
                         color=PROSE_COLOR, bold_color=G.TEXT) + 34
    return y - y0


def _ingredients_panel(c, payload, x, y, w):
    """The stat grid — never a sentence, and never model-written."""
    tiles = ingredient_tiles(payload.get('convective_assessment'))
    if not tiles:
        return 0
    a = payload['convective_assessment']
    tz = _tzinfo(payload)
    pad, gap = 22, 12
    cw = (w - 2 * pad - gap) / 2.0
    th = 66
    rows = (len(tiles) + 1) // 2

    notes = []
    mo = a.get('most_organized_hour') or {}
    if mo.get('valid_utc'):
        z, loc_t = _z_local(mo['valid_utc'], tz)
        notes.append("VALID {}{}".format(z, "  ·  " + loc_t if loc_t else ""))
    if a.get('peak_instability_time_utc') and \
            a['peak_instability_time_utc'] != mo.get('valid_utc'):
        z, loc_t = _z_local(a['peak_instability_time_utc'], tz)
        notes.append("PEAK CAPE {}{}".format(z, "  ·  " + loc_t if loc_t else ""))

    regime = a.get('regime')
    meaning = a.get('what_that_means') or ""
    reg_h = 0
    if regime:
        reg_words = (G.styled("Regime: **{}** ".format(regime), G.MUTED,
                              bold_color=G.CYAN_BRIGHT)
                     + G.styled("— " + meaning + "." if meaning else "", G.MUTED))
        reg_h = 18 + (G.line_count(reg_words, w - 2 * pad - 28, 15.5)) * 23 + 18

    h = (pad + 24 + rows * th + (rows - 1) * gap
         + (len(notes) * 20 + 12 if notes else 0)
         + (reg_h + 16 if reg_h else 0) + pad)
    c.panel(x, y, w, h, radius=16, fill=G.SURFACE, fill2=G.SURFACE_2)
    c.text(x + pad, y + pad, "STORM INGREDIENTS", size=13, kind="title",
           weight="bold", color=G.CYAN, spacing=0.32)

    ty = y + pad + 32
    for i, (label, value, unit) in enumerate(tiles):
        r, col = divmod(i, 2)
        c.stat_tile(x + pad + col * (cw + gap), ty + r * (th + gap), cw, th,
                    label, value, unit)
    ny = ty + rows * th + (rows - 1) * gap + 12
    for note in notes:
        c.text(x + pad, ny, note, kind="mono", weight="bold", color=G.FAINT,
               spacing=0.17,
               size=G.fit_size(note, w - 2 * pad, "mono", 11.5, "bold", spacing=0.17))
        ny += 20
    if reg_h:
        ry = ny + (4 if notes else 12)
        c.panel(x + pad, ry, w - 2 * pad, reg_h, radius=10,
                fill=G.mix(G.INSET, G.CYAN, 0.07), border=G.alpha(G.CYAN, 0.30),
                highlight=0, z=3)
        c.rich(x + pad + 14, ry + 16, w - 2 * pad - 28, reg_words, size=15.5,
               line_h=23, z=5)
    return h


TIMING_COLOR = G.mix(G.FAINT, G.CYAN, 0.55)


def _hazards_panel(c, payload, disc, x, y, w, skip_alerts=()):
    """The hazards list: what, and WHEN, with a real calendar date on every row.

    `skip_alerts` holds the active alerts' names. A hazard entry titled "Heat
    Advisory Today" beside a banner reading "Heat Advisory" is the duplication
    this layout exists to remove, and the writer cannot be relied on to avoid
    it — so it is dropped here.

    A HAZARD WITH NO TIMING IS NOT PRINTED. "Damaging wind possible" with no day
    on it is a fact about the week rather than something a reader can act on,
    and the panel is supplementary — the same content is in the prose — so
    dropping the row is safer than publishing an undated impact. `normalize`
    tries the writer's `when`, then the detail, then the title before it gets
    here, so this should be rare; it logs when it fires.
    """
    haz = []
    for hz in (disc.get('hazards') or []):
        if any(n and n in hz['title'].lower() for n in skip_alerts):
            continue
        if not hz.get('when'):
            log.warning("hazard dropped — no timing could be determined: %r",
                        hz.get('title') or hz.get('detail'))
            continue
        haz.append(hz)
    if not haz:
        return 0
    pad = 22
    inner = w - 2 * pad - 44
    rows = []
    for hz in haz:
        # The trailing space is load-bearing: spans are welded into one word
        # unless the SOURCE separates them, which is what keeps a period next to
        # the phrase it ends — and would otherwise give "lightningaccompany".
        words = (G.styled(hz['title'] + " ", G.TEXT, weight="bold")
                 + G.styled(hz['detail'],
                            G.SUCCESS if hz['kind'] == "calm" else G.MUTED))
        when = _stamp_dates(hz['when'], payload)
        rows.append((hz, words, G.line_count(words, inner, 15.5) * 23, when))
    h = pad + 26 + sum(max(r[2], 34) + 22 + 18 for r in rows) - 18 + pad
    c.panel(x, y, w, h, radius=16, fill=G.SURFACE, fill2=G.SURFACE_2)
    c.text(x + pad, y + pad, "HAZARDS & IMPACTS", size=13, kind="title",
           weight="bold", color=G.CYAN, spacing=0.32)
    ry = y + pad + 34
    for hz, words, wh, when in rows:
        color = G.KIND_COLOR.get(hz['kind'], G.CYAN)
        c.icon_badge(x + pad, ry - 4, 30, glyph=hz['kind'], color=color)
        c.rich(x + pad + 44, ry, inner, words, size=15.5, line_h=23, z=5)
        ty = ry + max(wh, 34) + 3
        c.text(x + pad + 44, ty, when, kind="mono", weight="bold",
               color=TIMING_COLOR, spacing=0.14,
               size=G.fit_size(when, inner, "mono", 11.5, "bold", spacing=0.14,
                               min_size=8.5))
        ry += max(wh, 34) + 22 + 18
    return h


_LEVEL = {"high": (1.00, G.CYAN, "HIGH"), "moderate": (0.62, G.WARNING, "MODERATE"),
          "low": (0.30, G.DANGER, "LOW")}


def _confidence_panel(c, disc, x, y, w):
    conf = disc.get('confidence') or {}
    periods, caveat = conf.get('periods') or [], conf.get('caveat') or ""
    if not periods:
        return 0
    pad = 22
    inner = w - 2 * pad
    # THE LEVEL WORD GETS ITS OWN ROW. It used to share one with the label,
    # right-aligned, and the label shrank to fill whatever was left over — but
    # `fit_size` bottoms out at its min_size and then just overflows, so a label
    # as ordinary as "Days 4-7 - cooling trend and scattered showers" ran
    # straight under MODERATE. Stacking them means neither has to yield: the
    # label wraps to as many lines as it needs and the word keeps its size.
    LABEL_SIZE, LABEL_LH = 15, 21
    label_hs = [c.wrapped_height(inner, p.get('label') or "",
                                 size=LABEL_SIZE, line_h=LABEL_LH) or LABEL_LH
                for p in periods]
    ROW_TAIL = 50            # word row, meter, and the gap to the next period
    cav_h = c.wrapped_height(inner, caveat, size=14.5, line_h=21) if caveat else 0
    h = (pad + 26 + sum(lh + ROW_TAIL for lh in label_hs)
         + (cav_h + 14 if cav_h else 0) + pad)
    c.panel(x, y, w, h, radius=16, fill=G.SURFACE, fill2=G.SURFACE_2)
    c.text(x + pad, y + pad, "FORECAST CONFIDENCE", size=13, kind="title",
           weight="bold", color=G.CYAN, spacing=0.32)
    ry = y + pad + 34
    for p, lh in zip(periods, label_hs):
        frac, color, word = _LEVEL.get(p['level'], _LEVEL['moderate'])
        c.paragraph(x + pad, ry, inner, p.get('label') or "", color=G.MUTED,
                    size=LABEL_SIZE, line_h=LABEL_LH)
        # Right-aligned over the right end of the bar it describes, so the word
        # still reads as the level and not as a second heading.
        c.text(x + pad + inner, ry + lh + 2, word, size=13, kind="title",
               weight="bold", color=color, ha="right", spacing=0.23)
        c.meter(x + pad, ry + lh + 26, inner, frac, color=color)
        ry += lh + ROW_TAIL
    if cav_h:
        c.paragraph(x + pad, ry + 12, inner, caveat, size=14.5, line_h=21,
                    color=G.FAINT)
    return h


def _layout_full(c, payload, disc):
    """Prose on the left, evidence on the right — the AFD write-up plus the
    numbers and hazards that back it, none of them said twice."""
    y = _header(c, payload, disc)
    y += _headline(c, MARGIN, y, CARD_W - 2 * MARGIN - 240, disc, size=40) + 46

    rail_x = MARGIN + PROSE_W + RAIL_GAP
    rail_w = CARD_W - MARGIN - rail_x
    col_w = (rail_w - 24) / 2.0
    top = y

    prose_h = _prose_column(c, payload, disc, MARGIN, top, PROSE_W)

    # Rail column A: what is happening now, and the numbers behind it.
    ay = top
    ah = _alert_banner(c, rail_x, ay, col_w, payload, disc)
    ay += ah + (22 if ah else 0)
    ih = _stats_panel(c, payload, rail_x, ay, col_w)
    ay += ih

    # Rail column B: what it means, and how sure we are.
    bx, by = rail_x + col_w + 24, top
    hh = _hazards_panel(c, payload, disc, bx, by, col_w,
                        skip_alerts=_alert_names(payload) if ah else ())
    by += hh + (22 if hh else 0)
    ch = _confidence_panel(c, disc, bx, by, col_w)
    by += ch

    y = top + max(prose_h, ay - top, by - top) + 40
    return y + _footer(
        c, _footer_left(disc, "FULL DISCUSSION"),
        "GENERATED {}".format(payload.get('generated_utc', '')), y) + 22


def render_card(payload, disc, output, style="full"):
    """Discussion card. `full` is the long-form write-up with its evidence rail;
    `short` is the headline and three topic tiles, sized to post as image 2
    beside the 7-day graphic.

    Drafts written before the structured schema (flat strings for hazards and
    confidence) are repaired by `normalize` on the way in, so an old
    `--from-json` bundle still renders rather than crashing the render job.
    """
    disc = normalize(dict(disc))
    layout = _layout_short if style == "short" else _layout_full
    h = layout(G.Card(CARD_W, None), payload, disc)      # dry pass: measure
    slack = 0
    if style == "short" and h < SHORT_H:
        slack, h = SHORT_H - h, SHORT_H
    c = G.Card(CARD_W, round(h))
    c.slack = slack
    layout(c, payload, disc)
    return c.save(output)


# ===========================================================================
# ENTRY POINTS
# ===========================================================================
def run(payload, out_dir=None, model_id=None, card="both", stamp=None,
        discussion=None, backend=None):
    """Write every requested artifact for an already-built payload.

    This is what `7dayrome.py --discussion` calls, so the discussion is written
    from the same data the poster just rendered.

    Pass `discussion` to skip the write step and render an EXISTING draft — the
    render-only half of the review loop. The GUI drafts and revises in its own
    process, then hands the approved draft back here so the artifacts are
    produced by exactly the same code path as an unreviewed run."""
    if discussion is None:
        if fb_llm is None or not fb_llm.available("text"):
            print(fb_llm.unavailable_reason("text") if fb_llm else
                  "AI features are unavailable in this install.", file=sys.stderr)
            return None
        disc = llm_discussion(payload, model_id, backend=backend)
        if not disc:
            print("The discussion request failed — see the log above.",
                  file=sys.stderr)
            return None
    else:
        disc = discussion

    key = re.sub(r'[^a-z0-9]+', '', (payload['location'].get('name') or 'city').lower())
    stamp = stamp or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = out_dir or os.path.join(OUTPUT_DIR, "city_discussion")
    made = {}

    # The draft is banked beside the artifacts, ALWAYS. Two reasons, and the
    # second is why it is not behind a flag:
    #   * Layout work must not cost a model run. Re-render this file with
    #     --from-json and the cards come back in about a second, identical every
    #     time, so a spacing change can be judged against the previous PNG
    #     instead of against a differently-worded draft.
    #   * It is the record of what the writer actually said for a card that has
    #     already been posted. Without it, "why did it say that" is unanswerable.
    bundle = os.path.join(out_dir, f"{key}_draft_{stamp}.json")
    try:
        os.makedirs(os.path.dirname(os.path.abspath(bundle)) or ".", exist_ok=True)
        with open(bundle, "w", encoding="utf-8") as f:
            json.dump({"payload": payload, "discussion": disc}, f, indent=1,
                      default=str)
        made['draft'] = bundle
    except Exception as e:                                # noqa: BLE001
        log.info("could not bank the draft (%s: %s)", type(e).__name__, e)

    # The editable text, beside the draft it belongs to. Not behind a flag and
    # not fatal: it is the only way to change a word on a PNG without another
    # model run, and it is worth nothing if it is not there the one time it is
    # wanted. A failure here must not take a good render down with it.
    P.step(0.76, "Writing the editable discussion text")
    try:
        made['text'] = write_discussion_text(
            payload, disc, text_path_for(out_dir, key, stamp))
        print(f"✅ Saved: {os.path.abspath(made['text'])}")
    except Exception as e:                                # noqa: BLE001
        log.warning("editable text not written (%s: %s)", type(e).__name__, e)
        print("⚠ the editable discussion text was not written — "
              f"{type(e).__name__}: {e}")

    P.step(0.80, "Writing the X post pack")
    txt, over = write_x_pack(payload, disc,
                             os.path.join(out_dir, f"{key}_x_pack_{stamp}.txt"))
    made['x_pack'] = txt
    print(f"✅ Saved: {os.path.abspath(txt)}")
    if over:
        print("   NOTE: " + ", ".join(f"post {i+1} is {n} chars (limit "
                                      f"{X_POST_CHARS})" for i, n in over))

    styles = ("full", "short") if card == "both" else (card,)
    for n, style in enumerate(styles):
        P.step(0.85 + 0.10 * n / len(styles), f"Rendering the {style} card")
        png = os.path.join(out_dir, f"{key}_discussion_{style}_{stamp}.png")
        render_card(payload, disc, png, style=style)
        made[f'card_{style}'] = png
        print(f"✅ Saved: {os.path.abspath(png)}")
    P.step(1.0, "Done")
    return {'discussion': disc, 'files': made}


def _engine():
    """The 7-day poster engine. `7dayrome` starts with a digit so it is not a
    legal import name — importlib takes it fine."""
    here = _fb_sources.ROOT
    sm = os.path.join(here, "state_maps")
    if sm not in sys.path:
        sys.path.insert(0, sm)
    return importlib.import_module("7dayrome")


def gather_standalone(city_key):
    """Fetch the city's forecast through the poster engine's own fetchers, so
    standalone runs share the poster's data path (a fresh fetch, though — see
    the module docstring)."""
    eng = _engine()
    # ValueError, not SystemExit: this is a library function as well as a CLI
    # one, and SystemExit is a BaseException — it slips past every `except
    # Exception` between here and the GUI's worker thread.
    if city_key not in eng.CITIES:
        raise ValueError(f"Unknown city '{city_key}' — choices: "
                         f"{', '.join(eng.CITIES)}")
    eng._apply_city(city_key)
    city = eng.CITIES[city_key]
    P.step(0.08, f"Fetching the NWS 7-day for {city.get('title') or city_key}")
    _curr, days = eng.get_weather_data()
    if not days:
        raise ValueError(f"No NWS forecast returned for {city_key}.")
    P.note(f"{len(days)} forecast days from the NWS grid")

    P.step(0.14, "Fetching the hourly grid, alerts and the current METAR")
    hourly = eng.get_hourly_forecast()
    alerts = eng.get_active_alerts()
    metar = eng.get_current_metar()
    P.note("active alert(s): " + ", ".join(
        str(a.get("event")) for a in alerts) if alerts else "no active alerts")
    P.note(f"METAR from {city.get('station') or '?'}" if metar
           else "no current METAR")

    P.step(0.20, "Fetching air quality and pollen")
    extras = eng.get_extra_open_meteo_data()
    return build_payload(city, days, hourly=hourly, alerts=alerts,
                         metar=metar, extras=extras)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte city forecast discussion + X post pack")
    ap.add_argument("--city", default="rome",
                    help="city key from the 7-day engine (rome, jax, biloxi, "
                         "atlanta, savannah)")
    ap.add_argument("--card", default="both", choices=("full", "short", "both"),
                    help="which discussion card(s) to render")
    ap.add_argument("--model", default=None, help="override the Claude model id")
    ap.add_argument("--engine", default=None,
                    choices=("auto", "local", "claude"),
                    help="which engine writes it: auto (local first, then "
                         "Claude), or force one. Forcing does NOT fall through "
                         "to the other — that is the point when comparing them "
                         "on the same forecast.")
    ap.add_argument("--outdir", default=None, help="output directory")
    ap.add_argument("--json", action="store_true",
                    help="dump the gathered forecast payload and exit "
                         "(no API call — use to check the inputs)")
    ap.add_argument("--from-json", default=None, metavar="PATH",
                    help="re-render a saved draft: a JSON file holding "
                         "{payload, discussion}. No fetch, no AI call. Every run "
                         "banks one as *_draft_*.json, so this is how you iterate "
                         "on the CARD without paying for a new write — and it is "
                         "how the GUI's review loop hands approved work back.")
    ap.add_argument("--from-text", default=None, metavar="PATH",
                    help="re-render from an edited *_discussion_*.txt: your "
                         "prose, no fetch, no AI call, and the cards stamped "
                         "EDITED BY HUMAN. Reads the sibling *_draft_*.json for "
                         "the forecast the cards are built from, so keep the two "
                         "together or pass --bundle.")
    ap.add_argument("--bundle", default=None, metavar="PATH",
                    help="the *_draft_*.json --from-text should read the "
                         "forecast from, when it does not sit beside the text")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    # --json's whole job is to be piped into something. The GUI scrapes stdout
    # for the narration, so the lines cannot simply move to stderr — but under
    # --json stdout belongs to the payload alone, and a PROGRESS line ahead of
    # it is what made `--json | jq` fail.
    if args.json:
        P.mute()

    if args.from_text:
        # The text carries your prose; the draft beside it carries the forecast
        # the cards, the tiles and the pack are built from. Re-rendering over
        # the same stamp is deliberate — the point of editing the text is to fix
        # THAT card, not to leave a numbered pile of near-copies in the output
        # directory. The rewritten text and draft carry the edits, so editing an
        # edit works.
        bpath = args.bundle or bundle_path_for(args.from_text)
        if not (bpath and os.path.exists(bpath)):
            print("No draft beside {} — expected {}. One is banked next to "
                  "every run; pass --bundle if you keep them apart.".format(
                      args.from_text,
                      os.path.basename(bpath) if bpath
                      else "<city>_draft_<stamp>.json"), file=sys.stderr)
            return 5
        with open(bpath, encoding="utf-8") as f:
            bundle = json.load(f)
        disc = dict(bundle["discussion"])
        try:
            edited = read_discussion_text(args.from_text)
        except (OSError, ValueError) as e:
            print(str(e), file=sys.stderr)
            return 5
        # Overlay rather than replace: the engine label and anything the file
        # does not round-trip stay as the draft had them.
        disc.update(edited)
        # Coming through --from-text means a person opened the prose and changed
        # it. The cards must say so — see provenance(). Sticky, because a card
        # re-rendered from an edited draft is still a human-edited card.
        disc['human_edited'] = True
        m = _TEXT_STEM_RE.match(
            os.path.splitext(os.path.basename(args.from_text))[0])
        P.step(0.30, f"Re-rendering from your edits ({len(edited)} section(s))")
        result = run(bundle["payload"], card=args.card, discussion=disc,
                     stamp=m.group('stamp') if m else None,
                     out_dir=(args.outdir
                              or os.path.dirname(os.path.abspath(args.from_text))))
        return 0 if result else 4

    if args.from_json:
        with open(args.from_json, encoding="utf-8") as f:
            bundle = json.load(f)
        P.step(0.30, "Rendering the approved draft")
        result = run(bundle["payload"], out_dir=args.outdir, card=args.card,
                     discussion=bundle["discussion"])
        return 0 if result else 4

    payload = gather_standalone(args.city.lower())
    if args.json:
        json.dump(payload, sys.stdout, indent=1, default=str)
        sys.stdout.write("\n")
        return 0
    result = run(payload, out_dir=args.outdir, model_id=args.model,
                 backend=(None if args.engine in (None, "auto") else args.engine),
                 card=args.card)
    return 0 if result else 4


if __name__ == "__main__":
    sys.exit(main())
