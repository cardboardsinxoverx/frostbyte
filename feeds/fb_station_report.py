"""fb_station_report.py — the raw observation behind one station, on ask.

The meso globe plots the measured world as station models: a dot, a barb, a
red temperature, a green dewpoint, a pressure. Those are the numbers the
engine already folded into its grids. What they are NOT is the report — the
remarks, the sky layers, the wave period, the pressure tendency, the "we
estimated this" flags an observer or a buoy actually transmitted.

So this fetches the report itself, verbatim, when a right-click asks for
one. It lives in its own module for the reason [fb_airsig_live] does: the
GUI process must be able to ask without importing an engine or a plotting
stack to do it.

WHY AT ASK TIME. The globe payload carries decoded values from the build,
which may be three quarters of an hour old; a METAR is reissued hourly and
amended between. Baking the text into the payload would routinely show a
report older than the station model drawn next to it, and the two would
disagree with no way to tell which was which. So the plotted numbers are
labelled with the build's own valid time, and the report is labelled with
its own — see [MesoPointWindow], which shows both and says so.

WHAT ELSE COMES BACK. A current report answers "what is it doing"; it does
not answer "how did it get here" or "what happens next", and both of those
are one more request to the same endpoint. So a station's dossier is three
things: the report, the few hours of reports behind it, and the terminal
forecast if the field issues one. All three are verbatim products; the two
READINGS that ride along — the TAF's validity line and the decoded remarks
from [fb_metar_rmk] — are FrostByte's own and sit outside the text where a
reading belongs.

    https://aviationweather.gov/api/data/metar   (METAR/SPECI, raw)
    https://aviationweather.gov/api/data/taf     (TAF, raw)
    https://www.ndbc.noaa.gov/data/latest_obs/   (NDBC buoys and C-MAN)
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

AWC_METAR = "https://aviationweather.gov/api/data/metar"
AWC_TAF = "https://aviationweather.gov/api/data/taf"
NDBC_LATEST = "https://www.ndbc.noaa.gov/data/latest_obs/%s.txt"


def _get(url, params=None, timeout=15):
    """One GET, returning stripped text or None. The import is in here so
    the GUI pays for requests only when a report is actually asked for."""
    import requests
    try:
        r = requests.get(url, params=params, timeout=timeout)
        r.raise_for_status()
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] station report: {url} failed ({e}).")
        return None
    text = (r.text or "").strip()
    return text or None


# How far back a station's column is asked for, and the most lines kept of
# the answer. The AWC's metar endpoint stops at 400 reports whatever the
# hours (so a month is "everything it has"); the cap is a backstop, not a
# budget — see metar_history.
HISTORY_HOURS = 720
HISTORY_CAP = 400


def metar_report(station_id, hours=0):
    """The raw METAR/SPECI text for an ICAO id, newest first, or None.

    `format=raw` on purpose: the decoded JSON is a second opinion about a
    product that is already the primary source, and a METAR carries its own
    day/hour group, so the text is self-dating."""
    sid = str(station_id or "").strip().upper()
    if not sid:
        return None
    return _get(AWC_METAR, {"ids": sid, "format": "raw", "hours": hours})


def buoy_report(station_id):
    """NDBC's latest-observation block for a buoy or C-MAN id, or None.

    This one is already a human-readable report — station name, the time it
    was taken, then a labelled line per measurement — so it is passed
    through exactly as served."""
    sid = str(station_id or "").strip().upper()
    if not sid:
        return None
    return _get(NDBC_LATEST % sid)


def _haversine_km(lat0, lon0, lat1, lon1):
    import math
    r0, r1 = math.radians(lat0), math.radians(lat1)
    dlat = r1 - r0
    dlon = math.radians(lon1 - lon0)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(r0) * math.cos(r1) * math.sin(dlon / 2) ** 2)
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(a)))


def nearest_metar(lat, lon, box_deg=1.2):
    """The closest reporting station to a point: a dict of
    {id, name, lat, lon, km, raw, time} or None.

    Asked by BOX rather than by id, because the caller is a finger on a map
    and has no station in mind -- this is "what is it actually doing on the
    ground under that cloud top", which is the question a satellite or radar
    picture raises and cannot answer. One request; the AWC hands back every
    station in the box with its position, so the nearest is picked here
    rather than by walking a local catalog that would go stale.
    """
    import requests
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return None
    bbox = "%.2f,%.2f,%.2f,%.2f" % (lat - box_deg, lon - box_deg,
                                    lat + box_deg, lon + box_deg)
    try:
        r = requests.get(AWC_METAR, params={"bbox": bbox, "format": "json"},
                         timeout=15)
        r.raise_for_status()
        rows = r.json()
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] nearest metar: fetch failed ({e}).")
        return None
    best = None
    for rec in rows or []:
        try:
            slat, slon = float(rec["lat"]), float(rec["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        raw = (rec.get("rawOb") or "").strip()
        if not raw:
            continue                       # a station in the box with
        km = _haversine_km(lat, lon, slat, slon)   # nothing to report is
        if best is None or km < best["km"]:        # not an answer
            best = {"id": rec.get("icaoId") or "", "name": rec.get("name") or "",
                    "lat": slat, "lon": slon, "km": km, "raw": raw,
                    "time": rec.get("reportTime") or ""}
    return best


def station_report(station_id, kind):
    """The report behind one plotted station: (text, source) or (None, why).

    `kind` is the globe payload's own "k" — "buoy" for NDBC/C-MAN, anything
    else is treated as a METAR site, which is what the payload means by
    "metar"."""
    sid = str(station_id or "").strip()
    if not sid:
        return None, "the globe has no id for this station"
    if kind == "buoy":
        text = buoy_report(sid)
        return ((text, "NDBC") if text else
                (None, f"NDBC has no current report posted for {sid.upper()}"))
    text = metar_report(sid)
    return ((text, "NWS AWC (ADDS)") if text else
            (None, f"the AWC returned no current METAR for {sid.upper()}"))


def taf_report(station_id):
    """The raw TAF text for an ICAO id, or None.

    Raw for the reason [metar_report] is: a TAF is the primary product, it
    carries its own issue group and validity period, and the decoded JSON is
    a second opinion about a document a forecaster signed.

    Most reporting stations are NOT terminal forecast sites, so None here is
    the ordinary answer rather than a failure — see [station_dossier], which
    says which of the two it got.
    """
    sid = str(station_id or "").strip().upper()
    if not sid:
        return None
    return _get(AWC_TAF, {"ids": sid, "format": "raw"})


def taf_window(raw, now=None):
    """FrostByte's own one-line reading of a TAF's header — when it was
    issued, what it covers, how much of that is still ahead — or None when
    the header will not parse.

    NOT a decode of the forecast. The window shows the TAF verbatim; what
    the text cannot say for itself is whether you are looking at something
    issued twenty minutes ago or an orphan that aged out overnight, and that
    is the one thing worth computing. Because it IS computed it is labelled
    as FrostByte's reading and sits outside the quoted product.

    The parse is [fb_taf.decode_taf], deliberately: the impacts band already
    reads TAF validity that way, and two readings of the same header that
    could disagree would be worse than none.
    """
    from datetime import datetime, timezone
    if not raw:
        return None
    # ONE clock for the parse and the reading: the header names a day of the
    # month, and which month that is depends on when you are asking.
    now = now or datetime.now(timezone.utc)
    try:
        import fb_taf
        dec = fb_taf.decode_taf(raw, ref=now)
    except Exception as e:                                    # noqa: BLE001
        print(f"[WARN] station report: TAF header unread ({e}).")
        return None
    if not dec or not dec.get("valid"):
        return None
    t0, t1 = dec["valid"]
    bits = []
    issued = dec.get("issued")
    if issued:
        bits.append("issued %s" % issued.strftime("%d/%H%MZ"))
    bits.append("covers %s to %s" % (t0.strftime("%d/%HZ"),
                                     t1.strftime("%d/%HZ")))
    if now < t0:
        bits.append("starts in %.0f h" % ((t0 - now).total_seconds() / 3600.0))
    elif now >= t1:
        # An expired TAF still served is not a forecast; say so loudly,
        # because the text itself looks exactly like a current one.
        bits.append("EXPIRED %.0f h ago"
                    % ((now - t1).total_seconds() / 3600.0))
    else:
        bits.append("%.0f h in, %.0f h still to run"
                    % ((now - t0).total_seconds() / 3600.0,
                       (t1 - now).total_seconds() / 3600.0))
    return " · ".join(bits)


def metar_history(station_id, hours=HISTORY_HOURS, cap=HISTORY_CAP):
    """The reports behind one station's current one, newest first, as a
    list of raw lines — [] when only the current one came back.

    WHY. The current report says what it is doing; it cannot say that the
    pressure has fallen four millibars since 06Z or that the wind has backed
    forty degrees. That is read down a column of reports, which is one more
    request to the endpoint already being asked.

    AS DEEP AS THE AWC GOES. Six hours and eight lines was the budget while
    the column shared one text box with the report, the remarks and the
    TAF, and a SPECI storm could bury the rest of the window. The column
    has its own scrolling box now (PointWindow), so the ask is the feed's
    own ceiling instead: `hours` back to a month, which the AWC answers with
    its last 400 reports (measured 2026-10-02 — 720 h on an hourly field
    came back as 400 lines reaching 14 days). `cap` keeps a field that
    somehow exceeds that from growing the window without bound.
    """
    text = metar_report(station_id, hours=hours)
    if not text:
        return []
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return lines[1:cap + 1]              # [0] is the current report, already
                                         # shown above it and not a trend


def station_dossier(station_id, kind, hours=HISTORY_HOURS):
    """Everything the network will say about one plotted station, in ONE
    worker-thread call:

        {"report": (text, source) or None, "why": str or None,
         "taf": (text, source, note) or None, "taf_why": str or None,
         "history": [line, ...]}

    Assembled here rather than in the GUI so a right-click costs one hop to
    a background thread instead of three, and so the buoy case is decided in
    one place: NDBC stations have no terminal forecast and no comparable
    hourly column, so they get neither and `taf_why` stays None — a heading
    explaining that a buoy issues no TAF would be noise, not information.
    """
    sid = str(station_id or "").strip()
    if not sid:
        return {"report": None, "why": "the globe has no id for this station",
                "taf": None, "taf_why": None, "history": []}
    if kind == "meso":
        # A mesonet station posts no coded report and no TAF; what the globe
        # plotted IS its report, and the window already shows that.
        return {"report": None,
                "why": "a mesonet station, read from IEM's current "
                       "conditions: it issues no METAR and no TAF",
                "taf": None, "taf_why": None, "history": [], "remarks": []}
    text, src = station_report(sid, kind)
    out = {"report": (text, src) if text else None,
           "why": None if text else src,
           "taf": None, "taf_why": None, "history": [], "remarks": []}
    if kind == "buoy":
        return out                # NDBC posts a labelled block, not a code
    if text:
        # Decoded here rather than in the window: the window's job is
        # layout, and it is handed everything already read.
        try:
            import fb_metar_rmk
            out["remarks"] = fb_metar_rmk.decode(text)
        except Exception as e:                                # noqa: BLE001
            print(f"[WARN] station report: remarks unread ({e}).")
    out["history"] = metar_history(sid, hours=hours)
    taf = taf_report(sid)
    if taf:
        out["taf"] = (taf, "NWS AWC (ADDS)", taf_window(taf))
    else:
        out["taf_why"] = ("no current TAF under %s — most stations that "
                          "report are not terminal forecast sites"
                          % sid.upper())
    return out
