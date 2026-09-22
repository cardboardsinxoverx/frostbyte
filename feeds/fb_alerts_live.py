"""fb_alerts_live.py — what the NWS has out for a state, right now.

The state picker knows which states the suite covers. It cannot say that
Georgia is under a Heat Advisory until 8 PM, which is the first thing worth
knowing before opening any map of it. This fetches that, on ask.

Its own module for the reason [fb_airsig_live] and [fb_station_report] are:
[wwa_overlay] already reads this feed, but it reads it to DRAW — it imports
cartopy, matplotlib and shapely to do so, and the GUI process must be able
to ask a question without paying for a plotting stack. The overlay owns the
geometry and the styling; this owns the words.

    https://api.weather.gov/alerts/active?area=<ST>&status=actual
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

ALERTS_URL = "https://api.weather.gov/alerts/active"
UA = "FrostByte (weather desktop app)"

# Loudest first. NWS `severity` is the field that survives across every
# product, and it is what a reader scanning a list needs sorted -- an
# Extreme sitting under three Minor advisories is a list that buried its
# own headline.
_SEVERITY_RANK = {"Extreme": 0, "Severe": 1, "Moderate": 2, "Minor": 3,
                  "Unknown": 4}


def severity_rank(sev):
    return _SEVERITY_RANK.get(str(sev or "").strip().title(), 5)


def active_alerts(area, timeout=15):
    """Every active alert for a two-letter state/marine area, loudest first.

    Returns a list of {event, severity, urgency, headline, area, expires,
    sender}, or None when the feed could not be reached — which is a
    different answer from "nothing is out" and must stay distinguishable.
    """
    import requests
    code = str(area or "").strip().upper()
    if not (len(code) == 2 and code.isalpha()):
        return None
    try:
        r = requests.get(ALERTS_URL,
                         params={"area": code, "status": "actual"},
                         timeout=timeout,
                         headers={"User-Agent": UA,
                                  "Accept": "application/geo+json"})
        r.raise_for_status()
        feats = r.json().get("features", [])
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] alerts: {code} fetch failed ({e}).")
        return None
    out = []
    for f in feats or []:
        p = (f or {}).get("properties") or {}
        event = (p.get("event") or "").strip()
        if not event:
            continue
        out.append({
            "event": event,
            "severity": (p.get("severity") or "").strip(),
            "urgency": (p.get("urgency") or "").strip(),
            "headline": (p.get("headline") or "").strip(),
            "area": (p.get("areaDesc") or "").strip(),
            "expires": (p.get("expires") or "").strip(),
            "sender": (p.get("senderName") or "").strip(),
        })
    out.sort(key=lambda a: (severity_rank(a["severity"]), a["event"]))
    return out


def summarize(alerts):
    """One line per alert for a list view: the event, who issued it, and how
    much of the state it covers. The headline carries the times in the NWS's
    own words, so it is passed through rather than reformatted."""
    lines = []
    for a in alerts or []:
        head = a["headline"] or a["event"]
        bits = [head]
        # An NWS headline usually ends "...by NWS Peachtree City GA", so the
        # sender is only worth adding when the headline did not already say
        # it — otherwise the line names the office twice.
        if a["sender"] and a["sender"] not in head:
            bits.append(a["sender"])
        area = a["area"]
        if area:
            # areaDesc is a semicolon list of every county; a state-wide
            # alert names dozens and would drown the line it rides on.
            zones = [z.strip() for z in area.split(";") if z.strip()]
            bits.append(zones[0] + (" +%d more" % (len(zones) - 1)
                                    if len(zones) > 1 else ""))
        lines.append(" · ".join(bits))
    return lines
