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

    https://aviationweather.gov/api/data/metar   (METAR/SPECI, raw)
    https://www.ndbc.noaa.gov/data/latest_obs/   (NDBC buoys and C-MAN)
"""

AWC_METAR = "https://aviationweather.gov/api/data/metar"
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
