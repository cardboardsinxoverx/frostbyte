"""FrostByte — Auto-Briefing (AFD-style narrative generator).

The app-level differentiator: one click turns the raw forecast for a point into
a written weather briefing — headline, synopsis, near-term, extended, hazards,
confidence — rendered as a FrostByte briefing card.

HYBRID by design:
  * Data gathering + a template/data-driven briefing run with NO API key, so
    every user gets a usable briefing for free.
  * When an ANTHROPIC_API_KEY (and the `anthropic` SDK) are present, the same
    structured data is handed to Claude, which writes a genuine AFD-style
    discussion in a forecaster's voice. Falls back to the template on any error.

Data = api.weather.gov (NWS): point metadata + hourly-ish forecast periods +
active alerts, plus the SPC Day-1 categorical outlook at the point. CONUS/US
only (NWS 404s outside the US).

USAGE:
  python3 auto_briefing.py <ICAO|lat/lon> [out.png] [--no-llm] [--model ID]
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
import textwrap
import logging
import argparse
from datetime import datetime, timezone

import numpy as np
import requests
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
# FrostByte anti-tamper dynamic background (guarded; never fatal).
try:
    from fb_watermark import draw_dynamic_background
except Exception:
    draw_dynamic_background = None

log = logging.getLogger("auto_briefing")
try:
    import fb_llm
except Exception:
    fb_llm = None
try:
    import fb_paths
    OUTPUT_DIR = os.path.join(fb_paths.OUTPUT_DIR, "auto_briefing")
except Exception:
    OUTPUT_DIR = os.path.join("output", "auto_briefing")
_HDRS = {'User-Agent': 'FrostByte-Briefing/1.0 (frostbyte weather app)'}
_NWS = "https://api.weather.gov"
DEFAULT_MODEL = os.environ.get("FROSTBYTE_BRIEFING_MODEL", "claude-opus-4-8")

# The six briefing sections, in render order.
SECTIONS = [
    ("headline", "Headline"),
    ("synopsis", "Synopsis"),
    ("near_term", "Near Term (Today / Tonight)"),
    ("extended", "Extended (Days 3–7)"),
    ("hazards", "Hazards"),
    ("confidence", "Forecast Confidence"),
]


# ===========================================================================
# DATA GATHERING (NWS + SPC)
# ===========================================================================
def _get_json(url, tries=3):
    for t in range(tries):
        try:
            r = requests.get(url, headers=_HDRS, timeout=30)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                raise ValueError(f"NWS 404 for {url} — location likely outside the US.")
        except ValueError:
            raise
        except Exception:                            # noqa: BLE001
            pass
    raise RuntimeError(f"NWS fetch failed: {url}")


def _spc_day1_risk(lat, lon):
    """SPC Day-1 categorical risk label at the point (MRGL/SLGT/ENH/MOD/HIGH),
    or None. Best-effort point-in-polygon on the public GeoJSON; non-fatal."""
    try:
        from matplotlib.path import Path
        gj = _get_json("https://www.spc.noaa.gov/products/outlook/"
                       "day1otlk_cat.lyr.geojson")
        best = None
        rank = {'TSTM': 0, 'MRGL': 1, 'SLGT': 2, 'ENH': 3, 'MOD': 4, 'HIGH': 5}
        for feat in gj.get('features', []):
            label = (feat.get('properties', {}) or {}).get('LABEL') \
                or (feat.get('properties', {}) or {}).get('DN')
            geom = feat.get('geometry', {}) or {}
            polys = geom.get('coordinates', [])
            if geom.get('type') == 'Polygon':
                polys = [polys]
            hit = False
            for poly in polys:
                for ring in poly:
                    if Path(np.asarray(ring)[:, :2]).contains_point((lon, lat)):
                        hit = True
                        break
                if hit:
                    break
            if hit and label and (best is None or rank.get(label, 0) > rank.get(best, 0)):
                best = label
        names = {'TSTM': 'General Thunderstorms', 'MRGL': 'Marginal (1/5)',
                 'SLGT': 'Slight (2/5)', 'ENH': 'Enhanced (3/5)',
                 'MOD': 'Moderate (4/5)', 'HIGH': 'High (5/5)'}
        return names.get(best) if best else None
    except Exception as e:                           # noqa: BLE001
        log.info("SPC risk unavailable: %s", e)
        return None


def gather(lat, lon):
    """Assemble the briefing inputs for a point: place name, forecast periods,
    active alerts, SPC Day-1 risk."""
    pt = _get_json(f"{_NWS}/points/{lat:.4f},{lon:.4f}")['properties']
    rel = (pt.get('relativeLocation', {}) or {}).get('properties', {}) or {}
    place = ", ".join(b for b in (rel.get('city'), rel.get('state')) if b) \
        or f"{lat:.2f}, {lon:.2f}"
    periods = _get_json(pt['forecast'])['properties']['periods']
    alerts = []
    for f in _get_json(f"{_NWS}/alerts/active?point={lat:.4f},{lon:.4f}").get('features', []):
        p = f.get('properties', {}) or {}
        alerts.append({'event': p.get('event'), 'severity': p.get('severity'),
                       'headline': p.get('headline'), 'urgency': p.get('urgency'),
                       'instruction': (p.get('instruction') or '')[:400]})
    return {
        'place': place, 'lat': lat, 'lon': lon,
        'office': pt.get('cwa') or pt.get('gridId'),
        'periods': periods, 'alerts': alerts,
        'spc_day1': _spc_day1_risk(lat, lon),
    }


# ===========================================================================
# TEMPLATE BRIEFING (no LLM)
# ===========================================================================
def template_briefing(d):
    """Assemble a data-driven briefing (no LLM) from the gathered data."""
    periods = d['periods']
    alerts = d['alerts']
    spc = d['spc_day1']

    if alerts:
        top = max(alerts, key=lambda a: {'Extreme': 3, 'Severe': 2, 'Moderate': 1,
                                         'Minor': 0}.get(a.get('severity'), 0))
        headline = f"{top['event']} in effect — {top.get('headline') or ''}".strip(" —")
    elif spc:
        headline = f"SPC {spc} severe-thunderstorm risk today for {d['place']}."
    elif periods:
        headline = f"{periods[0]['name']}: {periods[0]['shortForecast']}, " \
                   f"{periods[0]['temperature']}°{periods[0]['temperatureUnit']}."
    else:
        headline = f"Forecast briefing for {d['place']}."

    hi = [p['temperature'] for p in periods if p.get('isDaytime')]
    lo = [p['temperature'] for p in periods if not p.get('isDaytime')]
    synopsis = (f"Forecast for {d['place']} (NWS {d['office'] or ''}). "
                f"Daytime highs range {min(hi)}–{max(hi)}°F and overnight lows "
                f"{min(lo)}–{max(lo)}°F over the next {len(periods)//2} days. "
                if hi and lo else f"Forecast for {d['place']}. ")
    if periods:
        synopsis += periods[0]['detailedForecast']

    near = " ".join(f"{p['name']}: {p['detailedForecast']}" for p in periods[:3])
    extended = "  ".join(
        f"{p['name']} — {p['shortForecast']}, {'high' if p.get('isDaytime') else 'low'} "
        f"{p['temperature']}°{p['temperatureUnit']}, wind {p['windSpeed']} {p['windDirection']}."
        for p in periods[4:10])

    hz = []
    for a in alerts:
        hz.append(f"• {a['event']} ({a.get('severity','')}, {a.get('urgency','')}): "
                  f"{a.get('headline','')}")
    if spc:
        hz.append(f"• SPC Day-1 categorical risk: {spc}.")
    hazards = "\n".join(hz) if hz else "No active watches, warnings, or advisories. " \
        "No SPC severe risk highlighted for this point."

    confidence = ("Confidence is highest in the near term and decreases through the "
                  "extended period. This is a template briefing assembled directly "
                  "from the NWS gridded forecast — enable an Anthropic API key for a "
                  "forecaster-written discussion.")

    return {'headline': headline, 'synopsis': synopsis, 'near_term': near,
            'extended': extended, 'hazards': hazards, 'confidence': confidence,
            'engine': 'template'}


# ===========================================================================
# LLM BRIEFING (Claude, when a key + SDK are present)
# ===========================================================================
_SCHEMA = {
    "type": "object",
    "properties": {k: {"type": "string"} for k, _lbl in SECTIONS},
    "required": [k for k, _lbl in SECTIONS],
    "additionalProperties": False,
}
_SYS = (
    "You are an expert National Weather Service forecaster writing a plain-language "
    "Area Forecast Discussion (AFD)-style briefing for a single location. Write in a "
    "professional but readable forecaster voice. Use ONLY the data provided (NWS "
    "forecast periods, active alerts, SPC outlook) — never invent observations, "
    "numbers, or hazards. Be specific about timing and temperatures. If there are no "
    "hazards, say so plainly. Respond only with the final briefing content — no "
    "preamble, no meta-commentary."
)


def llm_briefing(d, model=DEFAULT_MODEL):
    """AFD-style briefing from whichever AI engine is configured, or None when
    none is (the caller falls back to the template).

    Unlike the other two discussion scripts this one has a real template path,
    so None here is a soft degrade rather than a failure.
    """
    if fb_llm is None:
        log.info("fb_llm unavailable — template briefing only")
        return None
    payload = {
        'location': d['place'], 'nws_office': d['office'],
        'active_alerts': d['alerts'],
        'spc_day1_categorical_risk': d['spc_day1'] or 'none',
        'forecast_periods': [
            {'name': p['name'], 'is_daytime': p.get('isDaytime'),
             'temp_f': p['temperature'], 'wind': f"{p['windSpeed']} {p['windDirection']}",
             'short': p['shortForecast'], 'detailed': p['detailedForecast']}
            for p in d['periods']],
    }
    # This used to hardcode thinking/output_config, which is a hard 400 on
    # Haiku 4.5 — a model that IS in FrostByte's picker. fb_llm.tuning gates
    # both on what the chosen model actually accepts.
    res = fb_llm.complete(
        system=_SYS,
        user="Write the briefing from this data:\n\n" + json.dumps(payload, indent=1),
        schema=_SCHEMA, max_tokens=4000, task="text", model_id=model)
    if res is None:
        return None
    out = res["data"]
    out['engine'] = res["engine"]
    return out


# ===========================================================================
# RENDER (briefing card)
# ===========================================================================
def _wrap(text, width):
    lines = []
    for para in str(text).split("\n"):
        lines.extend(textwrap.wrap(para, width=width) or [""])
    return lines


def render_card(d, brief, output):
    from forecast_meteogram import (draw_frostbyte_header, GLASS_ACCENT,
                                    FIG_BG_COLOR, TEXT_OUTLINE)
    wrap_w = 108
    # Pre-wrap every section to size the page.
    blocks = []
    for key, label in SECTIONS:
        body = brief.get(key, "").strip()
        if not body:
            continue
        blocks.append((label, _wrap(body, wrap_w)))
    total_lines = sum(2 + len(b) for _l, b in blocks)     # heading + gap + body

    W = 13.0
    line_in = 0.205
    top_pad, bot_pad = 1.7, 0.5
    H = top_pad + bot_pad + total_lines * line_in
    fig = plt.figure(figsize=(W, H), facecolor=FIG_BG_COLOR)

    valid = datetime.now(timezone.utc)
    title = f"Weather Briefing — {d['place']}"
    # Size the header off the product WIDTH (the stable dimension) so the title
    # bar, emblem, and title text stay proportional to the whole card no matter
    # how tall the briefing grows. draw_frostbyte_header takes height fractions,
    # so convert each width-relative target (inches) back to a height fraction.
    plate_h = (0.037 * W) / H
    badge_size = (0.055 * W) / H
    title_fs = 1.9 * W                       # ~25pt at the standard 13-in width
    if len(title) > 46:                      # taper so a long place can't overrun the plate
        title_fs *= 46.0 / len(title)
    draw_frostbyte_header(fig, title, x0=0.045, x1=0.955,
                          band_bottom=1.0 - (0.037 * W + 0.55) / H,
                          plate_h=plate_h, badge_size=badge_size,
                          badge_align='center', main_fontsize=title_fs)
    src = (f"NWS {d['office'] or ''}  ·  {len(d['periods'])} forecast periods  ·  "
           f"{len(d['alerts'])} active alert(s)  ·  SPC D1: {d['spc_day1'] or 'none'}"
           f"   ·   {brief.get('engine','template')}   ·   "
           f"generated {valid:%d %b %Y %H%MZ}")
    fig.text(0.045, 1.0 - 1.25 / H, src, fontsize=9.5, color=GLASS_ACCENT,
             fontweight='bold', path_effects=TEXT_OUTLINE, ha='left', va='center')

    y = 1.0 - top_pad / H
    dy = line_in / H
    for label, body in blocks:
        fig.text(0.045, y, label.upper(), fontsize=13, fontweight='bold',
                 color=GLASS_ACCENT, path_effects=TEXT_OUTLINE, va='top')
        y -= dy * 1.35
        for ln in body:
            fig.text(0.05, y, ln, fontsize=11, color='white', va='top',
                     family='DejaVu Sans')
            y -= dy
        y -= dy * 0.9

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    if draw_dynamic_background:
        draw_dynamic_background(fig, panels=None)
    plt.savefig(output, dpi=140, facecolor=fig.get_facecolor())
    plt.close(fig)
    print(f"✅ Saved: {output}", flush=True)
    return output


# ===========================================================================
# ORCHESTRATION + CLI
# ===========================================================================
def generate(lat, lon, output=None, use_llm=True, model=DEFAULT_MODEL):
    d = gather(lat, lon)
    print("PROGRESS 0.6 data gathered", flush=True)
    brief = (llm_briefing(d, model=model) if use_llm else None) or template_briefing(d)
    print(f"PROGRESS 0.85 briefing ({brief.get('engine')})", flush=True)
    tag = re.sub(r'[^A-Za-z0-9]+', '_', d['place'])[:30] or f"{lat:.2f}_{lon:.2f}"
    out = output or os.path.join(OUTPUT_DIR, f"briefing_{tag}.png")
    return render_card(d, brief, out)


def _parse_location(loc):
    parts = [p for p in re.split(r'[,/\s]+', loc.strip()) if p]
    if len(parts) == 2:
        try:
            return float(parts[0]), float(parts[1])
        except ValueError:
            pass
    try:                                             # ICAO via airportsdata
        import airportsdata
        ap = airportsdata.load('ICAO').get(loc.strip().upper())
        if ap:
            return ap['lat'], ap['lon']
    except Exception:                                # noqa: BLE001
        pass
    raise SystemExit(f"Could not parse location '{loc}' (use lat/lon or ICAO).")


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte auto-briefing (AFD-style).")
    p.add_argument('location', help="ICAO or lat/lon (e.g. KATL or 33.64/-84.43)")
    p.add_argument('output', nargs='?', default=None)
    p.add_argument('--no-llm', action='store_true', help="skip Claude, template only")
    p.add_argument('--model', default=DEFAULT_MODEL)
    args = p.parse_args(argv)
    lat, lon = _parse_location(args.location)
    generate(lat, lon, output=args.output, use_llm=not args.no_llm, model=args.model)


if __name__ == '__main__':
    logging.basicConfig(level=logging.INFO, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
