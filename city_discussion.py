"""FrostByte — City Forecast Discussion (AFD-style write-up + X post pack).

Companion to the city 7-day posters. The poster shows WHAT the forecast is; this
writes the reasoning a broadcaster would say over it — the pattern, the timing,
what actually matters this week — and packages it three ways:

  * an AFD-style discussion card (the long-form write-up, poster-adjacent)
  * a short card sized to post as image 2 next to the 7-day graphic
  * an X text pack: a lead post, a numbered thread, and alt-text for the poster

REQUIRES AN AI ENGINE — either the bundled local model or an Anthropic API key
(see fb_llm; a keyless install uses the local one). No template fallback — the
value here is the prose.

TWO WAYS IN, and the first is the one that matters:

  1. FROM THE POSTER RUN (preferred). `state maps/7dayrome.py --discussion`
     hands over the EXACT data it just rendered. This is the whole point: NWS
     reissues every few hours, so a discussion that re-fetches can quietly
     contradict the graphic sitting next to it on the timeline. Same numbers,
     same run, no drift.

  2. STANDALONE. `python3 city_discussion.py --city rome` imports the poster
     engine and calls its own fetchers, so the data path is still shared code —
     but it is a NEW fetch, and if a poster was made minutes earlier the two can
     disagree. Use it to write a discussion without regenerating the poster.

USAGE:
  python3 city_discussion.py --city rome [--card full|short|both] [--model ID]
  python3 city_discussion.py --city rome --json     # inputs only, no API call
"""
import os
import re
import sys
import json
import textwrap
import logging
import argparse
import importlib
from datetime import datetime, timezone

import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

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

# The long-form card's sections, in render order. Mirrors auto_briefing's shape
# so the two products read as one family.
SECTIONS = [
    ("headline", "Headline"),
    ("synopsis", "Pattern Synopsis"),
    ("near_term", "Today and Tonight"),
    ("extended", "Days 3-7"),
    ("hazards", "Hazards and Impacts"),
    ("confidence", "Forecast Confidence"),
]

# NOTE — "Storm Ingredients" is NOT in SECTIONS, and that is deliberate. It is
# rendered by `format_ingredients()` straight from the derived assessment, and
# the model never touches it. See that function for what happened when it did.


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
        return {"office": cwa, "issued": prod.get("issuanceTime", ""),
                "text": (prod.get("productText") or "").strip()[:6000]}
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
        # Through tomorrow morning: convection is a day-1/day-2 question, and
        # every extra hour is another fetch.
        return fb_sounding.point_parameters(lat, lon,
                                            hours=(1, 4, 7, 10, 13, 16))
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

    cape = _num(best.get("mucape_jkg")) or _num(best.get("mlcape_jkg"))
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
        limiter = ("instability is the limiting ingredient — MUCAPE peaks near "
                   "{:.0f} J/kg".format(cape))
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
            "mucape_jkg": _num(best.get("mucape_jkg")),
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
    if mo.get("mucape_jkg") is not None:
        bits.append("MUCAPE {:.0f} J/kg{}".format(
            mo["mucape_jkg"], f" at {hour}" if hour else ""))
    if mo.get("mlcin_jkg") is not None:
        bits.append("MLCIN {:.0f} J/kg".format(mo["mlcin_jkg"]))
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
    snd = fetch_sounding_params(lat, lon)
    if snd:
        ctx["sounding_parameters"] = snd
        # The reduced version goes in ALONGSIDE the table, not instead of it:
        # the model quotes from this, and the table stays available for anything
        # the summary does not cover.
        summary = summarize_sounding(snd)
        if summary:
            ctx["convective_assessment"] = summary
    afd = fetch_afd(lat, lon)
    if afd:
        ctx["local_forecast_discussion"] = afd
    spc = fetch_spc_outlooks(lat, lon)
    if spc:
        ctx["spc_convective_outlook"] = spc
    conv = fetch_convective(lat, lon)
    if conv:
        ctx["convective_parameters"] = conv
    return ctx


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
            log.info("context unavailable (%s: %s)", type(e).__name__, e)
    return out


# ===========================================================================
# LLM
# ===========================================================================
_SCHEMA = {
    "type": "object",
    "properties": {
        **{k: {"type": "string"} for k, _l in SECTIONS},
        "x_lead": {"type": "string"},
        "x_thread": {"type": "array", "items": {"type": "string"}},
        "alt_text": {"type": "string"},
    },
    "required": [k for k, _l in SECTIONS] + ["x_lead", "x_thread", "alt_text"],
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
    "THE MECHANISM SOURCES — use them, this is what makes it a discussion "
    "rather than a summary. The NWS day/night periods describe conditions, not "
    "causes; the blocks below tell you WHY, and when they are present you are "
    "expected to reason from them:\n"
    "  convective_assessment — START HERE when it is present. FrostByte has "
    "already reduced the hourly sounding table to the numbers that decide the "
    "convective story: the regime, the peak MUCAPE and effective bulk shear "
    "with their times, the composites, the strongest cap, and which ingredient "
    "is holding the threat down. These figures are computed, not estimated — "
    "quote them directly.\n"
    "    NAME THE LIMITING INGREDIENT. When `limiting_ingredient` is present it "
    "is the single most useful sentence you can write, because it says why the "
    "day is what it is: say it in plain language with its numbers ('roughly "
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
    "    PREFER THE EFFECTIVE-LAYER VALUES. `supercell_composite_effective`, "
    "`effective_srh_m2s2` and `effective_bulk_shear_kt` are computed over the "
    "layer that can actually feed an updraft and against a storm-depth-scaled "
    "shear, which is what SPC plots; the `_fixed_layer` versions are a "
    "stand-in and run higher on a capped or elevated profile. When the two "
    "disagree, quote the effective one and say so.\n"
    "    DO NOT WRITE OUT THE PARAMETER VALUES. The card already prints an exact "
    "'Storm Ingredients' line, formatted by the app from these same numbers, so "
    "you do not need to reproduce them and must not restate them from memory — "
    "a figure you retype is a figure you can get wrong. Reason FROM them and "
    "describe what they support in words ('enough instability to build storms "
    "but not the deep-layer shear to organize them'). If a specific figure is "
    "genuinely essential to a sentence, copy it character-for-character from "
    "`most_organized_hour` and give the hour with it; never round it, never "
    "estimate it, and never pair a shear figure from one hour with instability "
    "from another.\n"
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
    "days. Use US units and US spelling. No emoji anywhere.\n\n"
    "SECTIONS: headline — one sentence, the single thing that matters this week. "
    "synopsis — the shape of the week and what drives it. near_term — today and "
    "tonight in detail. extended — days 3 through 7, focused on trends and the "
    "days that stand out. hazards — heat, cold, storms, wind, air quality, or "
    "any active alert, with timing; if the week is genuinely quiet, say so "
    "plainly instead of manufacturing concern. confidence — where the forecast "
    "is solid and where it could shift.\n\n"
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


def llm_discussion(payload, model_id=None):
    """The written discussion + X pack, or None on any failure.

    Runs on whichever engine fb_llm resolves — the bundled local model on a
    keyless install, Claude when a key is configured. Budget generously: the cap
    covers thinking AND output together, and an under-budgeted request does not
    error, it returns empty strings for the later fields.
    """
    res = fb_llm.complete(
        system=_SYS,
        user=("Write the discussion and X pack for this forecast:\n\n"
              + json.dumps(payload, indent=1, default=str)),
        schema=_SCHEMA, max_tokens=24000, task="text", model_id=model_id)
    if res is None:
        return None
    out = res["data"]
    missing = [lbl for k, lbl in SECTIONS if not (out.get(k) or "").strip()]
    if missing:
        log.warning("empty section(s): %s", ", ".join(missing))
    out['engine'] = res["engine"]
    return out


def revise(payload, current, note, model_id=None):
    """Apply one reviewer note to an existing draft.

    Returns the full revised draft with `verdict` and `response` set, or None.
    See fb_ai.REVIEW_PROTOCOL — a request the forecast data will not carry gets
    declined rather than written, which is the point of reviewing at all."""
    return fb_ai.revise(_SYS, _SCHEMA, payload, current, note,
                        model_id=model_id, max_tokens=24000,
                        data_label="forecast data") if fb_ai else None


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
        f"generated {payload['generated_utc']}  ·  {disc.get('engine', '')}",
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
# CARD
# ===========================================================================
def _wrap(text, width):
    lines = []
    for para in str(text).split("\n"):
        lines.extend(textwrap.wrap(para, width=width) or [""])
    return lines


def render_card(payload, disc, output, style="full"):
    """Discussion card. `full` is the long-form AFD write-up; `short` is the
    headline + hazards + the thread, sized to post as image 2 beside the
    7-day graphic."""
    from forecast_meteogram import (draw_frostbyte_header, GLASS_ACCENT,
                                    FIG_BG_COLOR, TEXT_OUTLINE)
    loc = payload['location']
    if style == "short":
        blocks = [("Headline", _wrap(disc.get("headline", ""), 96)),
                  ("Hazards", _wrap(disc.get("hazards", ""), 96))]
        for i, p in enumerate((disc.get("x_thread") or [])[:4], start=1):
            blocks.append((f"Point {i}", _wrap(p, 96)))
        wrap_w = 96
    else:
        blocks = []
        for k, lbl in SECTIONS:
            if (disc.get(k) or "").strip():
                blocks.append((lbl, _wrap(disc[k], 108)))
            # The parameter callout goes in after the hazards it supports, and
            # is formatted from the derived assessment rather than from anything
            # the model wrote — see format_ingredients().
            if k == "hazards":
                ing = format_ingredients(payload.get("convective_assessment"))
                if ing:
                    blocks.append(("Storm Ingredients", _wrap(ing, 108)))
        wrap_w = 108
    total_lines = sum(2 + len(b) for _l, b in blocks)

    W, line_in, top_pad, bot_pad = 13.0, 0.205, 1.7, 0.5
    H = top_pad + bot_pad + total_lines * line_in
    fig = plt.figure(figsize=(W, H), facecolor=FIG_BG_COLOR)

    title = f"Forecast Discussion — {loc.get('title') or loc.get('name')}"
    title_fs = 1.9 * W
    if len(title) > 46:
        title_fs *= 46.0 / len(title)
    draw_frostbyte_header(fig, title, x0=0.045, x1=0.955,
                          band_bottom=1.0 - (0.037 * W + 0.55) / H,
                          plate_h=(0.037 * W) / H, badge_size=(0.055 * W) / H,
                          badge_align='center', main_fontsize=title_fs)

    days = payload.get('seven_day') or []
    src = (f"{loc.get('station','')}  ·  {len(days)}-day NWS forecast"
           f"  ·  {len(payload.get('active_alerts') or [])} active alert(s)"
           f"  ·  {disc.get('engine', '')}"
           f"  ·  generated {payload['generated_utc']}")
    fig.text(0.045, 1.0 - 1.25 / H, src, fontsize=9.5, color=GLASS_ACCENT,
             fontweight='bold', path_effects=TEXT_OUTLINE, ha='left', va='center')

    y, dy = 1.0 - top_pad / H, line_in / H
    for label, body in blocks:
        fig.text(0.045, y, label.upper(), fontsize=13, fontweight='bold',
                 color=GLASS_ACCENT, path_effects=TEXT_OUTLINE, va='top')
        y -= dy
        for ln in body:
            fig.text(0.045, y, ln, fontsize=11, color='white', va='top',
                     family='DejaVu Sans')
            y -= dy
        y -= dy

    os.makedirs(os.path.dirname(os.path.abspath(output)) or ".", exist_ok=True)
    fig.savefig(output, dpi=150, facecolor=FIG_BG_COLOR)
    plt.close(fig)
    return output


# ===========================================================================
# ENTRY POINTS
# ===========================================================================
def run(payload, out_dir=None, model_id=None, card="both", stamp=None,
        discussion=None):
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
        disc = llm_discussion(payload, model_id)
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

    txt, over = write_x_pack(payload, disc,
                             os.path.join(out_dir, f"{key}_x_pack_{stamp}.txt"))
    made['x_pack'] = txt
    print(f"✅ Saved: {os.path.abspath(txt)}")
    if over:
        print("   NOTE: " + ", ".join(f"post {i+1} is {n} chars (limit "
                                      f"{X_POST_CHARS})" for i, n in over))

    for style in (("full", "short") if card == "both" else (card,)):
        png = os.path.join(out_dir, f"{key}_discussion_{style}_{stamp}.png")
        render_card(payload, disc, png, style=style)
        made[f'card_{style}'] = png
        print(f"✅ Saved: {os.path.abspath(png)}")
    return {'discussion': disc, 'files': made}


def _engine():
    """The 7-day poster engine. `7dayrome` starts with a digit so it is not a
    legal import name — importlib takes it fine."""
    here = os.path.dirname(os.path.abspath(__file__))
    sm = os.path.join(here, "state maps")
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
    _curr, days = eng.get_weather_data()
    if not days:
        raise ValueError(f"No NWS forecast returned for {city_key}.")
    return build_payload(eng.CITIES[city_key], days,
                         hourly=eng.get_hourly_forecast(),
                         alerts=eng.get_active_alerts(),
                         metar=eng.get_current_metar(),
                         extras=eng.get_extra_open_meteo_data())


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="FrostByte city forecast discussion + X post pack")
    ap.add_argument("--city", default="rome",
                    help="city key from the 7-day engine (rome, jax, biloxi, "
                         "atlanta, savannah)")
    ap.add_argument("--card", default="both", choices=("full", "short", "both"),
                    help="which discussion card(s) to render")
    ap.add_argument("--model", default=None, help="override the Claude model id")
    ap.add_argument("--outdir", default=None, help="output directory")
    ap.add_argument("--json", action="store_true",
                    help="dump the gathered forecast payload and exit "
                         "(no API call — use to check the inputs)")
    ap.add_argument("--from-json", default=None, metavar="PATH",
                    help="render an approved draft: a JSON file holding "
                         "{payload, discussion}. No fetch, no AI call — this is "
                         "how the GUI's review loop hands work back.")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if args.from_json:
        with open(args.from_json, encoding="utf-8") as f:
            bundle = json.load(f)
        print("PROGRESS: 60 Rendering the approved draft", flush=True)
        result = run(bundle["payload"], out_dir=args.outdir, card=args.card,
                     discussion=bundle["discussion"])
        print("PROGRESS: 100 Done", flush=True)
        return 0 if result else 4

    print(f"PROGRESS: 10 Fetching the {args.city} forecast", flush=True)
    payload = gather_standalone(args.city.lower())
    if args.json:
        print(json.dumps(payload, indent=1, default=str))
        return 0
    print("PROGRESS: 45 Writing the discussion", flush=True)
    result = run(payload, out_dir=args.outdir, model_id=args.model,
                 card=args.card)
    print("PROGRESS: 100 Done", flush=True)
    return 0 if result else 4


if __name__ == "__main__":
    sys.exit(main())
