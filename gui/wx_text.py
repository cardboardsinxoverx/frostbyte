#!/usr/bin/env python3
"""wx_text.py — the text side of the Utilities tab: products, obs, status.

WHY THIS IS NOT IN frostbyte.py. The original CLI carries metar/taf/alerts and
imports cartopy, geopandas, matplotlib and metpy at module scope to do it. That
is four to six seconds of import before a single byte moves, which is fine for
a job that then renders a map and absurd for one that fetches 8 KB of text.
Everything here is stdlib plus requests, so a forecast discussion comes back in
about the time the request takes.

WHAT IT COVERS, and what was missing before it:

  product / marine  Any NWS text product by its PIL and issuing office — the
                    AFD behind the forecast, the hazardous weather outlook, the
                    coastal and offshore and high seas forecasts. The app could
                    show you the zone forecast but not the reasoning under it.
  pirep             Pilot reports near a field. Nothing in the tree fetched
                    these at all, which left the aviation set at METAR, TAF and
                    AIRMET/SIGMET with the one truly observational leg missing.
  buoy / ship       Marine surface observations as text. Buoys were plotted on
                    maps and never listed; ship reports were absent entirely,
                    and offshore they are frequently the only surface truth
                    between the coast and the satellite.
  raob              Which radiosonde sites actually flew this cycle. The logic
                    existed in skewt_avail.py and nothing exposed it.
  status            Latest cycle actually on the wire for each model and feed.
                    Answers "is 12Z up yet" before you queue a batch instead of
                    after a job fails.

EVERY COMMAND PRINTS TO STDOUT AND NOTHING ELSE. The GUI runs these as ordinary
jobs and routes stdout to the preview pane, the same contract the older text
utilities use.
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
import argparse
import concurrent.futures as futures
import html
import math
import re
import sys
from datetime import datetime, timedelta, timezone

import requests

try:
    import fb_wxmath as WX
except ImportError:                                          # pragma: no cover
    WX = None

# The NWS API rejects requests without a User-Agent that identifies the caller,
# and asks for contact details in it. Everything else here is happier with one
# too — NDBC in particular throttles the default python-requests string.
UA = "FrostByte/1.0 (weather workstation; usmclane92@gmail.com)"
HEADERS = {"User-Agent": UA}
NWS_API = "https://api.weather.gov"
TIMEOUT = 30


class Failure(Exception):
    """A fetch that failed in a way worth telling the user about plainly."""


def _get(url, timeout=TIMEOUT, tries=3, accept=None, params=None):
    """GET with retries. Raises Failure with the reason, never a traceback.

    A traceback in the preview pane tells a forecaster nothing actionable; the
    message this raises says which host refused and what it said."""
    headers = dict(HEADERS)
    if accept:
        headers["Accept"] = accept
    last = ""
    for attempt in range(tries):
        try:
            r = requests.get(url, headers=headers, params=params, timeout=timeout)
            if r.status_code == 404:
                raise Failure(f"nothing published at that address (404)\n  {r.url}")
            if r.status_code == 204:
                return ""            # "no content" is an answer, not an error
            r.raise_for_status()
            return r.text
        except Failure:
            raise
        except requests.RequestException as e:
            last = str(e)
            if attempt < tries - 1:
                continue
    raise Failure(f"couldn't reach {url}\n  {last}")


def _json(url, **kw):
    import json
    txt = _get(url, accept="application/geo+json", **kw)
    try:
        return json.loads(txt) if txt else {}
    except ValueError as e:
        raise Failure(f"unreadable reply from {url}: {e}") from None


def _utc_now():
    return datetime.now(timezone.utc)


def _age_str(minutes):
    """Human age. Minutes under two hours, then hours, then days + hours."""
    if minutes is None:
        return "—"
    if minutes < 120:
        return f"{minutes:.0f} min"
    hours = minutes / 60.0
    if hours < 48:
        return f"{hours:.1f} h"
    return f"{int(hours // 24)}d {hours % 24:.0f}h"


def _rule(width=78, char="-"):
    return char * width


def _need_wx(what):
    """Guard the commands that cannot work without the math module.

    product, pirep and status are pure fetch-and-print and stand alone; the
    marine and sounding commands convert units and measure ranges, so they need
    fb_wxmath and should say so once, up front, rather than get most of the way
    through a table and die on a formatter."""
    if WX is None:
        raise Failure(f"{what} needs fb_wxmath.py, which isn't importable from "
                      f"{__file__}. The other commands still work.")


def _point_arg(text):
    """--near takes anything fb_wxmath can read: DD, DMS, packed, even MGRS."""
    _need_wx("a position lookup")
    try:
        return WX.parse_latlon(text)
    except ValueError as e:
        raise Failure(str(e)) from None


# ==========================================================================
# NWS text products (AFD, HWO, SPS, marine, tropical …)
# ==========================================================================
# The PILs worth putting in front of someone, with what they actually are.
# Anything not listed still works — the fetch takes any three-letter PIL — this
# is the menu, not the limit.
PRODUCT_TYPES = [
    ("AFD", "Area Forecast Discussion — the reasoning behind the forecast"),
    ("HWO", "Hazardous Weather Outlook — days 1-7 hazards, plain language"),
    ("SPS", "Special Weather Statement — sub-warning hazards happening now"),
    ("NOW", "Short Term Forecast — the next few hours"),
    ("PNS", "Public Information Statement — storm surveys, records, notices"),
    ("LSR", "Local Storm Report — what was actually observed on the ground"),
    ("CLI", "Daily Climate Report — yesterday's numbers against the record"),
    ("RWR", "Regional Weather Roundup — a state's observations in one table"),
    ("RTP", "Regional Max/Min Temperature and Precipitation table"),
    ("ZFP", "Zone Forecast Product — the worded public forecast"),
    ("FWF", "Fire Weather Forecast"),
    ("ESF", "Hydrologic Outlook"),
    ("FFA", "Flood Watch"),
    ("SVS", "Severe Weather Statement — follow-ups on active warnings"),
    ("TCD", "Tropical Cyclone Discussion (NHC/CPHC)"),
    ("TCP", "Tropical Cyclone Public Advisory (NHC/CPHC)"),
    ("TCM", "Tropical Cyclone Forecast/Advisory — the numbers (NHC/CPHC)"),
    ("TWO", "Tropical Weather Outlook — the 7-day formation odds"),
    ("TWD", "Tropical Weather Discussion — the whole basin, twice daily"),
    ("CWF", "Coastal Waters Forecast"),
    ("NSH", "Nearshore Marine Forecast"),
    ("OFF", "Offshore Waters Forecast"),
    ("HSF", "High Seas Forecast"),
    ("MIM", "Marine Interpretation Message"),
    ("SMW", "Special Marine Warning"),
    ("MWS", "Marine Weather Statement"),
]
MARINE_TYPES = ("CWF", "NSH", "OFF", "HSF", "MIM", "SMW", "MWS")


def cmd_product(args):
    pil = (args.pil or "").upper().strip()
    if args.list_types:
        print("--- NWS text products this tool knows by name ---")
        print("(any other three-letter PIL works too — this is the menu, "
              "not the limit)\n")
        for code, blurb in PRODUCT_TYPES:
            print(f"  {code}   {blurb}")
        return 0
    if not pil:
        raise Failure("a product type is required, e.g. AFD (try --list-types)")

    if args.list_offices:
        data = _json(f"{NWS_API}/products/types/{pil}/locations")
        locs = data.get("locations", {}) or {}
        print(f"--- Offices issuing {pil} ({len(locs)}) ---\n")
        for code in sorted(locs):
            name = locs[code] or ""
            print(f"  {code}   {name}")
        return 0

    office = (args.office or "").upper().strip()
    if office:
        url = f"{NWS_API}/products/types/{pil}/locations/{office}"
        where = f"{pil} from {office}"
    else:
        url = f"{NWS_API}/products/types/{pil}"
        where = f"{pil} (all offices)"
    listing = _json(url).get("@graph", []) or []
    if not listing:
        raise Failure(f"no {where} has been issued recently.\n"
                      f"  Check the office ID with:  --list-offices")

    count = max(1, int(args.count))
    print(f"--- Latest {min(count, len(listing))} of {len(listing)} "
          f"{where} ---")
    for entry in listing[:count]:
        issued = entry.get("issuanceTime", "")
        wfo = entry.get("issuingOffice", "")
        name = entry.get("productName", "")
        print()
        print(_rule())
        print(f"{name or pil} — {wfo} — issued {issued}")
        print(_rule())
        body = _json(entry["@id"]).get("productText", "")
        print(body.rstrip() if body else "(the product came back empty)")
    return 0


def cmd_marine(args):
    """Marine text products. Same fetch as `product`, friendlier front door.

    Marine PILs are keyed by the issuing office the same way the land products
    are, but the offices are the marine ones (AT1/AT2 for Atlantic high seas,
    the coastal WFOs for CWF), which is not obvious from the land menu."""
    if args.list_types:
        print("--- Marine text products ---\n")
        for code, blurb in PRODUCT_TYPES:
            if code in MARINE_TYPES:
                print(f"  {code}   {blurb}")
        print("\nUse --list-offices with a type to see who issues it, "
              "e.g.  marine --type HSF --list-offices")
        return 0
    args.pil = (args.type or "CWF").upper()
    return cmd_product(args)


# ==========================================================================
# PIREPs
# ==========================================================================
def cmd_pirep(args):
    """Pilot reports within a radius of a field.

    Raw is the point: a PIREP is already the most compressed form of what a
    pilot saw, and every forecaster who needs one reads the raw string faster
    than any decode of it. The optional decode expands only the fields people
    actually squint at (level, aircraft, turbulence, icing, sky) and leaves the
    original line above it."""
    icao = (args.id or "").upper().strip()
    if not icao:
        raise Failure("an ICAO is required, e.g. KATL")
    txt = _get("https://aviationweather.gov/api/data/pirep",
               params={"id": icao, "distance": int(args.radius),
                       "age": float(args.age), "format": "raw"})
    reports = [ln.strip() for ln in (txt or "").splitlines() if ln.strip()]
    hdr = (f"--- Pilot reports within {int(args.radius)} nm of {icao}, "
           f"last {float(args.age):g} h ---")
    print(hdr)
    if not reports:
        print(f"\nNothing filed. That is a real answer and a common one — "
              f"PIREPs are voluntary,\nand a quiet area on a smooth day "
              f"produces none. Widen with --radius / --age\nbefore concluding "
              f"the feed is down.")
        return 0
    print(f"{len(reports)} report(s), newest first\n")
    for line in reports:
        print(line)
        if args.decode:
            bits = _decode_pirep(line)
            if bits:
                print(f"      -> {bits}")
    return 0


_PIREP_TURB = {"NEG": "none", "LGT": "light", "MOD": "moderate",
               "SEV": "severe", "EXTRM": "extreme"}
_PIREP_SKY = {"SKC": "clear", "CLR": "clear", "FEW": "few", "SCT": "scattered",
              "BKN": "broken", "OVC": "overcast"}


def _decode_pirep(line):
    """The handful of PIREP fields worth expanding, as one short phrase."""
    out = []
    m = re.search(r'/FL(\d{3})', line)
    if m:
        out.append(f"FL{m.group(1)} ({int(m.group(1)) * 100:,} ft)")
    m = re.search(r'/TP\s*([A-Z0-9]+)', line)
    if m:
        out.append(f"aircraft {m.group(1)}")
    m = re.search(r'/TB\s*([A-Z]+)', line)
    if m:
        out.append(f"turbulence {_PIREP_TURB.get(m.group(1), m.group(1).lower())}")
    m = re.search(r'/IC\s*([A-Z]+)', line)
    if m:
        out.append(f"icing {_PIREP_TURB.get(m.group(1), m.group(1).lower())}")
    m = re.search(r'/SK\s*([A-Z]{3})', line)
    if m and m.group(1) in _PIREP_SKY:
        out.append(f"sky {_PIREP_SKY[m.group(1)]}")
    return ", ".join(out)


# ==========================================================================
# Buoys and ships
# ==========================================================================
NDBC_LATEST = "https://www.ndbc.noaa.gov/data/latest_obs/latest_obs.txt"
NDBC_REALTIME = "https://www.ndbc.noaa.gov/data/realtime2/{station}.txt"
NDBC_SHIPS = "https://www.ndbc.noaa.gov/ship_obs.php"

_MISSING = {"MM", "-", "--", "----", "-----", ""}


def _num(tok):
    """A field or None. NDBC writes missing as MM, the ship page as a dash."""
    if tok is None or tok.strip() in _MISSING:
        return None
    try:
        return float(tok)
    except ValueError:
        return None


def _fmt(val, fmt="{:.0f}", conv=None):
    if val is None:
        return "—"
    return fmt.format(conv(val) if conv else val)


def cmd_buoy(args):
    _need_wx("buoy observations")
    if args.station:
        return _buoy_station(args)
    if not args.near:
        raise Failure("give a station (--station 41008) or a position "
                      "(--near \"31.4,-80.9\")")
    lat, lon = _point_arg(args.near)
    rows = _parse_latest_obs(_get(NDBC_LATEST))
    within = []
    for row in rows:
        d = WX.great_circle(lat, lon, row["lat"], row["lon"])["nm"]
        if d <= float(args.radius):
            row["dist"] = d
            within.append(row)
    within.sort(key=lambda r: r["dist"])
    print(f"--- Moored buoy / C-MAN observations within "
          f"{float(args.radius):g} nm of {WX.format_dd(lat, lon)} ---")
    print(f"    latest report from each station · winds kt · seas ft · "
          f"pressure hPa · temps °C")
    if not within:
        print(f"\nNo station reporting inside {float(args.radius):g} nm. "
              f"Widen with --radius.")
        return 0
    print()
    print(f"{'STN':<8}{'NM':>6}{'BRG':>5}  {'AGE':>7}  {'WIND':>10}{'GST':>6}"
          f"{'SEAS':>7}{'DPD':>5}{'PRES':>8}{'AIR':>6}{'SEA':>6}{'DEW':>6}")
    print(_rule(80))
    for row in within[:int(args.count)]:
        brg = WX.great_circle(lat, lon, row["lat"], row["lon"])["initial_bearing"]
        wind = ("—" if row["wdir"] is None and row["wspd"] is None else
                f"{_fmt(row['wdir'], '{:03.0f}')}/{_fmt(row['wspd'], '{:.0f}', WX.mps_to_kt)}")
        print(f"{row['stn']:<8}{row['dist']:>6.0f}{brg:>5.0f}  "
              f"{_age_str(row['age_min']):>7}  {wind:>10}"
              f"{_fmt(row['gst'], '{:.0f}', WX.mps_to_kt):>6}"
              f"{_fmt(row['wvht'], '{:.1f}', WX.m_to_ft):>7}"
              f"{_fmt(row['dpd']):>5}"
              f"{_fmt(row['pres'], '{:.1f}'):>8}"
              f"{_fmt(row['atmp'], '{:.1f}'):>6}"
              f"{_fmt(row['wtmp'], '{:.1f}'):>6}"
              f"{_fmt(row['dewp'], '{:.1f}'):>6}")
    if len(within) > int(args.count):
        print(f"\n… and {len(within) - int(args.count)} more inside the radius "
              f"(raise --count).")
    print(f"\nA station missing a field reports —; buoys carry different "
          f"sensor packages,\nand a payload failure shows the same way.")
    return 0


def _parse_latest_obs(text):
    """NDBC's every-station snapshot -> rows. Metric, as published.

    Columns: STN LAT LON YYYY MM DD hh mm WDIR WSPD GST WVHT DPD APD MWD PRES
    PTDY ATMP WTMP DEWP VIS TIDE."""
    now = _utc_now()
    rows = []
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        f = line.split()
        if len(f) < 20:
            continue
        try:
            lat, lon = float(f[1]), float(f[2])
            when = datetime(int(f[3]), int(f[4]), int(f[5]), int(f[6]),
                            int(f[7]), tzinfo=timezone.utc)
        except (ValueError, IndexError):
            continue
        rows.append({
            "stn": f[0], "lat": lat, "lon": lon, "when": when,
            "age_min": (now - when).total_seconds() / 60.0,
            "wdir": _num(f[8]), "wspd": _num(f[9]), "gst": _num(f[10]),
            "wvht": _num(f[11]), "dpd": _num(f[12]), "pres": _num(f[15]),
            "ptdy": _num(f[16]), "atmp": _num(f[17]), "wtmp": _num(f[18]),
            "dewp": _num(f[19]),
        })
    return rows


def _buoy_station(args):
    """One station's recent history, straight off its realtime2 file."""
    stn = args.station.upper().strip()
    try:
        text = _get(NDBC_REALTIME.format(station=stn))
    except Failure as e:
        raise Failure(f"station {stn}: {e}\n  Station IDs are five characters "
                      f"(41008, 44013, SRST2). Find one near a point with "
                      f"--near.") from None
    lines = [ln for ln in text.splitlines() if ln.strip()]
    data = [ln for ln in lines if not ln.startswith("#")]
    count = max(1, int(args.count))
    print(f"--- NDBC {stn}: last {min(count, len(data))} observations ---")
    print(f"    winds kt · seas ft · pressure hPa · temps °C\n")
    print(f"{'TIME (UTC)':<18}{'WIND':>10}{'GST':>6}{'SEAS':>7}{'DPD':>5}"
          f"{'PRES':>8}{'TDY':>6}{'AIR':>6}{'SEA':>6}{'DEW':>6}{'VIS':>6}")
    print(_rule(84))
    for line in data[:count]:
        f = line.split()
        if len(f) < 15:
            continue
        try:
            when = datetime(int(f[0]), int(f[1]), int(f[2]), int(f[3]),
                            int(f[4]), tzinfo=timezone.utc)
        except ValueError:
            continue
        wdir, wspd = _num(f[5]), _num(f[6])
        wind = f"{_fmt(wdir, '{:03.0f}')}/{_fmt(wspd, '{:.0f}', WX.mps_to_kt)}"
        print(f"{when:%d %b %H%M}Z     {wind:>10}"
              f"{_fmt(_num(f[7]), '{:.0f}', WX.mps_to_kt):>6}"
              f"{_fmt(_num(f[8]), '{:.1f}', WX.m_to_ft):>7}"
              f"{_fmt(_num(f[9])):>5}"
              f"{_fmt(_num(f[12]), '{:.1f}'):>8}"
              # 17 is PTDY; 18 is TIDE. The realtime2 column order is not the
              # latest_obs one — PTDY sits after VIS here and before ATMP there.
              f"{_fmt(_num(f[17]) if len(f) > 17 else None, '{:+.1f}'):>6}"
              f"{_fmt(_num(f[13]), '{:.1f}'):>6}"
              f"{_fmt(_num(f[14]), '{:.1f}'):>6}"
              f"{_fmt(_num(f[15]) if len(f) > 15 else None, '{:.1f}'):>6}"
              f"{_fmt(_num(f[16]) if len(f) > 16 else None, '{:.1f}'):>6}")
    return 0


def cmd_ship(args):
    """Ship observations, optionally the ones near a point.

    Offshore, past the buoy line and short of a satellite pass, a ship report
    is frequently the only surface truth there is. NDBC posts them for a couple
    of hours; they are not archived here and there is no gap-filling — what the
    page has is what got transmitted."""
    _need_wx("ship observations")
    hours = max(1, min(24, int(args.hours)))
    raw = _get(NDBC_SHIPS, params={"uom": "M", "time": hours})
    rows = _parse_ship_obs(raw)
    if not rows:
        raise Failure("NDBC returned no ship observations at all — either the "
                      "page changed shape or the feed is down.")

    near = None
    if args.near:
        lat, lon = _point_arg(args.near)
        near = (lat, lon)
        keep = []
        for row in rows:
            d = WX.great_circle(lat, lon, row["lat"], row["lon"])["nm"]
            if d <= float(args.radius):
                row["dist"] = d
                keep.append(row)
        keep.sort(key=lambda r: r["dist"])
        rows = keep
        print(f"--- Ship observations within {float(args.radius):g} nm of "
              f"{WX.format_dd(lat, lon)}, last {hours} h ---")
    else:
        rows.sort(key=lambda r: r["hour"], reverse=True)
        print(f"--- Ship observations worldwide, last {hours} h ---")
    print(f"    winds kt · seas ft · pressure hPa · temps °C")
    print(f"    Not every ship is a US Voluntary Observing Ship participant; "
          f"NDBC posts what it gets.")
    if not rows:
        print(f"\nNothing inside the radius. Ships are where the traffic is — "
              f"open ocean off the\nshipping lanes can be empty for hours. "
              f"Widen with --radius or --hours.")
        return 0
    print()
    dist_col = f"{'NM':>6}{'BRG':>5}" if near else f"{'LAT':>8}{'LON':>9}"
    print(f"{'SHIP':<10}{'HR':>4}{dist_col}  {'WIND':>10}{'GST':>6}"
          f"{'SEAS':>7}{'PRES':>8}{'TDY':>6}{'AIR':>6}{'SEA':>6}{'DEW':>6}")
    print(_rule(84))
    for row in rows[:int(args.count)]:
        if near:
            brg = WX.great_circle(near[0], near[1], row["lat"], row["lon"])["initial_bearing"]
            where = f"{row['dist']:>6.0f}{brg:>5.0f}"
        else:
            where = f"{row['lat']:>8.1f}{row['lon']:>9.1f}"
        wind = ("—" if row["wdir"] is None and row["wspd"] is None else
                f"{_fmt(row['wdir'], '{:03.0f}')}/"
                f"{_fmt(row['wspd'], '{:.0f}', WX.mps_to_kt)}")
        print(f"{row['ship'][:10]:<10}{row['hour']:>3.0f}Z{where}  {wind:>10}"
              f"{_fmt(row['gst'], '{:.0f}', WX.mps_to_kt):>6}"
              f"{_fmt(row['wvht'], '{:.1f}', WX.m_to_ft):>7}"
              f"{_fmt(row['pres'], '{:.1f}'):>8}"
              f"{_fmt(row['ptdy'], '{:+.1f}'):>6}"
              f"{_fmt(row['atmp'], '{:.1f}'):>6}"
              f"{_fmt(row['wtmp'], '{:.1f}'):>6}"
              f"{_fmt(row['dewp'], '{:.1f}'):>6}")
    if len(rows) > int(args.count):
        print(f"\n… and {len(rows) - int(args.count)} more (raise --count).")
    print(f"\nShips reporting as 'SHIP' are anonymized by the sender; a call "
          f"sign is the vessel's own.")
    return 0


def _parse_ship_obs(page):
    """Pull the fixed-width report rows out of NDBC's ship_obs page.

    The page carries ONE <pre> block per hour, each with its own header and a
    trailing count line, so a parser that grabs the first block silently drops
    two thirds of the reports. Columns (metric):
    SHIP HOUR LAT LON WDIR WSPD GST WVHT DPD PRES PTDY ATMP WTMP DEWP VIS TCC …"""
    rows = []
    for block in re.findall(r'<pre[^>]*>(.*?)</pre>', page, re.S | re.I):
        text = html.unescape(re.sub(r'<[^>]+>', '', block))
        for line in text.splitlines():
            f = line.split()
            if len(f) < 14 or not re.match(r'^[A-Z0-9]{3,}$', f[0]):
                continue                      # header, rule, or count line
            try:
                hour = float(f[1])
                lat, lon = float(f[2]), float(f[3])
            except ValueError:
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            rows.append({
                "ship": f[0], "hour": hour, "lat": lat, "lon": lon,
                "wdir": _num(f[4]), "wspd": _num(f[5]), "gst": _num(f[6]),
                "wvht": _num(f[7]), "dpd": _num(f[8]), "pres": _num(f[9]),
                "ptdy": _num(f[10]), "atmp": _num(f[11]), "wtmp": _num(f[12]),
                "dewp": _num(f[13]),
            })
    return rows


# ==========================================================================
# Radiosonde availability
# ==========================================================================
def cmd_raob(args):
    """Which radiosonde sites have a sounding at a cycle.

    The whole US network no longer goes up at 00Z and 12Z — sites fly 06/18,
    00/18, 12/18, and a few fly one cycle a day. skewt_avail.py works this out
    for the Skew-T map picker; this puts the same answer in front of a person
    deciding whether a cross-section is worth attempting."""
    _need_wx("the sounding cycle default")
    try:
        import skewt_avail
    except ImportError as e:                                 # pragma: no cover
        raise Failure(f"skewt_avail is missing: {e}") from None

    if args.cycle:
        cycle = skewt_avail.resolve_cycle(args.cycle)
    else:
        # Default to the last main cycle that has had time to post. Asking for
        # 12Z at 1215Z gets an empty listing and reads as a grounded network,
        # so the two-hour lag is what keeps the default answer honest; 06 and
        # 18 are still reachable with --cycle for the sites that fly them.
        cycle = skewt_avail.resolve_cycle(
            WX.synoptic_cycle(every_hours=12, lag_hours=2).hour)
    codes, source = skewt_avail.observed_availability(cycle)
    scheduled = skewt_avail.scheduled_availability(cycle)

    # RAOB_SITES rows are (lat, lon, name, icao, wmo, spc_id, cycles, …), so
    # the place name is index 2 and the surveyed launch cycles are index 6 —
    # worth showing, since "not seen at 12Z" means nothing for a site that only
    # ever flies 00 and 18.
    names, cycles = {}, {}
    try:
        import skewt_raob_sites
        for code, row in getattr(skewt_raob_sites, "RAOB_SITES", {}).items():
            names[code] = row[2] if len(row) > 2 else code
            cycles[code] = row[6] if len(row) > 6 else ""
    except Exception:                                        # noqa: BLE001
        pass

    print(f"--- Radiosonde availability, {cycle:%Y-%m-%d %HZ} ---")
    if source == "live":
        print(f"    {len(codes)} site(s) with a sounding on the wire "
              f"(SPC + IEM listings)")
    else:
        print(f"    {len(codes)} site(s) EXPECTED — neither listing answered, "
              f"so this is the\n    surveyed launch schedule, which can be "
              f"wrong about any one balloon.")
    print()
    for code in sorted(codes):
        flies = cycles.get(code, "")
        print(f"  {code:<6}{names.get(code, ''):<28}"
              f"{'flies ' + flies if flies else ''}")

    missing = sorted(set(scheduled) - set(codes))
    if missing and source == "live":
        print(f"\n--- Scheduled for {cycle:%H}Z but not seen ({len(missing)}) ---")
        print("    A site can be missing because it did not fly, or because "
              "its data has not\n    posted yet. Both look identical from "
              "here.\n")
        for code in missing:
            print(f"  {code:<6}{names.get(code, '')}")
    return 0


# ==========================================================================
# Data availability board
# ==========================================================================
S3_LIST = "https://{bucket}.s3.amazonaws.com/"


def _s3_keys(bucket, prefix, delimiter=None, max_keys=1000, timeout=20):
    """Anonymous S3 listing over plain HTTPS. -> (keys, common_prefixes)

    Deliberately not s3fs: the status board wants one cheap listing per bucket
    with a hard timeout, and s3fs is a process-wide singleton with a directory
    cache that never expires — exactly the thing that makes a status board lie
    about what is on the wire."""
    params = {"list-type": "2", "prefix": prefix, "max-keys": str(max_keys)}
    if delimiter:
        params["delimiter"] = delimiter
    xml = _get(S3_LIST.format(bucket=bucket), params=params, timeout=timeout,
               tries=2)
    keys = re.findall(r'<Key>([^<]+)</Key>', xml)
    prefixes = re.findall(r'<Prefix>([^<]+)</Prefix>', xml)
    return keys, prefixes


def _check_gfs():
    """Newest GFS cycle on the NOAA open-data bucket, and how far it has run."""
    now = _utc_now()
    for back in range(0, 4):
        day = now - timedelta(hours=6 * back)
        for hh in (18, 12, 6, 0):
            cycle = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if cycle > now:
                continue
            prefix = (f"gfs.{cycle:%Y%m%d}/{hh:02d}/atmos/"
                      f"gfs.t{hh:02d}z.pgrb2.0p25.f")
            keys, _ = _s3_keys("noaa-gfs-bdp-pds", prefix)
            fhrs = sorted({int(m.group(1)) for k in keys
                           if (m := re.search(r'\.f(\d{3})$', k))})
            if fhrs:
                return {"cycle": cycle, "detail": f"through F{max(fhrs):03d}",
                        "late_after_h": 9.0}
    return {"cycle": None, "detail": "no cycle found in the last 24 h"}


def _check_hrrr():
    now = _utc_now()
    for back in range(0, 8):
        cycle = (now - timedelta(hours=back)).replace(minute=0, second=0,
                                                      microsecond=0)
        prefix = (f"hrrr.{cycle:%Y%m%d}/conus/"
                  f"hrrr.t{cycle:%H}z.wrfsfcf")
        keys, _ = _s3_keys("noaa-hrrr-bdp-pds", prefix, max_keys=200)
        fhrs = sorted({int(m.group(1)) for k in keys
                       if (m := re.search(r'wrfsfcf(\d{2})\.grib2$', k))})
        if fhrs:
            return {"cycle": cycle, "detail": f"through F{max(fhrs):02d}",
                    "late_after_h": 3.0}
    return {"cycle": None, "detail": "no cycle found in the last 8 h"}


def _check_nam():
    now = _utc_now()
    for back in range(0, 4):
        day = now - timedelta(hours=6 * back)
        for hh in (18, 12, 6, 0):
            cycle = day.replace(hour=hh, minute=0, second=0, microsecond=0)
            if cycle > now:
                continue
            prefix = f"nam.{cycle:%Y%m%d}/nam.t{hh:02d}z.awphys"
            keys, _ = _s3_keys("noaa-nam-pds", prefix, max_keys=200)
            fhrs = sorted({int(m.group(1)) for k in keys
                           if (m := re.search(r'awphys(\d{2})\.tm00\.grib2$', k))})
            if fhrs:
                return {"cycle": cycle, "detail": f"through F{max(fhrs):02d}",
                        "late_after_h": 9.0}
    return {"cycle": None, "detail": "no cycle found in the last 24 h"}


def _check_ecmwf():
    """ECMWF open data: 00Z and 12Z carry the long runs; 06/18 are short."""
    now = _utc_now()
    for back in range(0, 5):
        cycle = now - timedelta(hours=6 * back)
        hh = (cycle.hour // 6) * 6
        cycle = cycle.replace(hour=hh, minute=0, second=0, microsecond=0)
        url = (f"https://data.ecmwf.int/forecasts/{cycle:%Y%m%d}/"
               f"{hh:02d}z/ifs/0p25/oper/")
        try:
            page = _get(url, timeout=20, tries=1)
        except Failure:
            continue
        steps = sorted({int(m) for m in re.findall(r'-(\d+)h-oper-fc\.grib2', page)})
        if steps:
            return {"cycle": cycle, "detail": f"through F{max(steps):03d}",
                    "late_after_h": 16.0 if hh in (0, 12) else 10.0}
    return {"cycle": None, "detail": "no cycle found in the last 30 h"}


def _check_goes(bucket, label):
    """Newest ABI CONUS multiband file. The scan is every five minutes, so this
    is the sharpest liveness signal on the board."""
    now = _utc_now()
    for back in range(0, 4):
        t = now - timedelta(hours=back)
        prefix = f"ABI-L2-MCMIPC/{t:%Y}/{t.timetuple().tm_yday:03d}/{t:%H}/"
        keys, _ = _s3_keys(bucket, prefix, max_keys=400)
        stamps = []
        for k in keys:
            m = re.search(r'_s(\d{4})(\d{3})(\d{2})(\d{2})(\d{2})', k)
            if m:
                yr, doy, hh, mm, ss = (int(g) for g in m.groups())
                stamps.append(datetime(yr, 1, 1, hh, mm, ss, tzinfo=timezone.utc)
                              + timedelta(days=doy - 1))
        if stamps:
            return {"cycle": max(stamps), "detail": f"{label} CONUS scan",
                    "late_after_h": 0.5}
    return {"cycle": None, "detail": f"{label}: nothing in the last 4 h"}


def _check_mrms():
    page = _get("https://mrms.ncep.noaa.gov/data/2D/"
                "MergedReflectivityQCComposite/", timeout=20, tries=2)
    stamps = sorted(re.findall(r'_(\d{8})-(\d{6})\.grib2\.gz', page))
    if not stamps:
        return {"cycle": None, "detail": "no files listed"}
    ymd, hms = stamps[-1]
    when = datetime.strptime(ymd + hms, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)
    return {"cycle": when, "detail": "merged reflectivity composite",
            "late_after_h": 0.5}


def _check_nhc():
    import json
    txt = _get("https://www.nhc.noaa.gov/CurrentStorms.json", timeout=20, tries=2)
    data = json.loads(txt or "{}")
    storms = data.get("activeStorms", []) or []
    if not storms:
        return {"cycle": _utc_now(), "detail": "no active systems", "late_after_h": None}
    bits = []
    for s in storms[:6]:
        bits.append(f"{s.get('name', '?')} ({s.get('binNumber', s.get('id', '?'))}"
                    f" {s.get('intensity', '?')} kt)")
    newest = None
    for s in storms:
        stamp = s.get("lastUpdate") or ""
        try:
            when = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            newest = when if newest is None or when > newest else newest
        except ValueError:
            pass
    return {"cycle": newest or _utc_now(),
            "detail": f"{len(storms)} active: " + ", ".join(bits),
            "late_after_h": 12.0}


def _check_simple(url, label, timeout=15):
    """Liveness only: it answered or it didn't."""
    _get(url, timeout=timeout, tries=1)
    return {"cycle": _utc_now(), "detail": f"{label} responding",
            "late_after_h": None}


STATUS_CHECKS = [
    ("GFS 0.25°", _check_gfs),
    ("HRRR CONUS", _check_hrrr),
    ("NAM 12 km", _check_nam),
    ("ECMWF IFS", _check_ecmwf),
    ("GOES-East", lambda: _check_goes("noaa-goes19", "GOES-19")),
    ("GOES-West", lambda: _check_goes("noaa-goes18", "GOES-18")),
    ("MRMS radar", _check_mrms),
    ("NHC storms", _check_nhc),
    ("api.weather.gov", lambda: _check_simple(f"{NWS_API}/", "NWS API")),
    ("aviationweather", lambda: _check_simple(
        "https://aviationweather.gov/api/data/metar?ids=KATL&format=raw",
        "AWC API")),
]


def cmd_status(args):
    """What is actually on the wire right now, one line per feed.

    A synoptic cycle rolling over on the wall clock says nothing about whether
    the data for it exists. This asks each source what it HAS, so the answer to
    "is 12Z up yet" comes before the batch instead of after the failure."""
    wanted = None
    if args.only:
        wanted = {w.strip().lower() for w in args.only.split(",") if w.strip()}
    checks = [(n, f) for n, f in STATUS_CHECKS
              if wanted is None or any(w in n.lower() for w in wanted)]
    if not checks:
        raise Failure(f"nothing matches --only {args.only!r}. Known: "
                      + ", ".join(n for n, _ in STATUS_CHECKS))

    print(f"--- Data availability, {_utc_now():%Y-%m-%d %H:%M}Z ---")
    print("    Latest cycle or frame each source actually has, not the cycle "
          "the clock says.\n")
    results = {}
    with futures.ThreadPoolExecutor(max_workers=min(10, len(checks))) as pool:
        jobs = {pool.submit(fn): name for name, fn in checks}
        try:
            done = list(futures.as_completed(jobs, timeout=120))
        except futures.TimeoutError:
            # One wedged source must not cost you the board. Whatever finished
            # is reported; the rest fall through to the "no answer" line below,
            # which is itself the useful signal.
            done = [j for j in jobs if j.done()]
        for job in done:
            name = jobs[job]
            try:
                results[name] = job.result()
            except Failure as e:
                results[name] = {"cycle": None, "detail": str(e).split("\n")[0],
                                 "error": True}
            except Exception as e:                           # noqa: BLE001
                results[name] = {"cycle": None,
                                 "detail": f"{type(e).__name__}: {e}",
                                 "error": True}

    print(f"{'SOURCE':<18}{'LATEST':<20}{'AGE':>9}  {'STATE':<7} DETAIL")
    print(_rule(96))
    for name, _fn in checks:
        r = results.get(name)
        if r is None:
            print(f"{name:<18}{'—':<20}{'—':>9}  {'SLOW':<7} "
                  f"no answer inside the time limit")
            continue
        cycle = r.get("cycle")
        if cycle is None:
            print(f"{name:<18}{'—':<20}{'—':>9}  {'DOWN':<7} {r.get('detail', '')}")
            continue
        age_min = (_utc_now() - cycle).total_seconds() / 60.0
        limit = r.get("late_after_h")
        state = "OK"
        if limit is not None and age_min > limit * 60.0:
            state = "LATE"
        print(f"{name:<18}{cycle:%Y-%m-%d %H:%M}Z    {_age_str(age_min):>9}  "
              f"{state:<7} {r.get('detail', '')}")
    print("\nLATE means the newest thing on the wire is older than that "
          "source's normal posting\ninterval — usually an upstream delay, "
          "occasionally a feed that has stopped.")
    return 0


# ==========================================================================
def main(argv=None):
    p = argparse.ArgumentParser(
        prog="wx_text.py",
        description="Text weather products, marine observations and feed status.")
    sub = p.add_subparsers(dest="command", required=True)

    pr = sub.add_parser("product", help="Any NWS text product by PIL (AFD, HWO, …)")
    pr.add_argument("pil", nargs="?", help="Product type, e.g. AFD")
    pr.add_argument("--office", "-o", default="", help="Issuing office, e.g. FFC")
    pr.add_argument("--count", "-n", type=int, default=1, help="How many (newest first)")
    pr.add_argument("--list-types", action="store_true", help="List common product types")
    pr.add_argument("--list-offices", action="store_true", help="List offices issuing this type")
    pr.set_defaults(func=cmd_product)

    mr = sub.add_parser("marine", help="Coastal, offshore and high seas forecasts")
    mr.add_argument("--type", "-t", default="CWF", help="CWF, NSH, OFF, HSF, MIM…")
    mr.add_argument("--office", "-o", default="", help="Issuing office, e.g. AT2")
    mr.add_argument("--count", "-n", type=int, default=1)
    mr.add_argument("--list-types", action="store_true")
    mr.add_argument("--list-offices", action="store_true")
    mr.set_defaults(func=cmd_marine, pil="")

    pi = sub.add_parser("pirep", help="Pilot reports near a field")
    pi.add_argument("id", nargs="?", default="", help="ICAO, e.g. KATL")
    pi.add_argument("--radius", "-r", type=float, default=200, help="nm (default 200)")
    pi.add_argument("--age", "-a", type=float, default=3, help="hours back (default 3)")
    pi.add_argument("--decode", action="store_true", help="Expand level/type/turbulence")
    pi.set_defaults(func=cmd_pirep)

    bu = sub.add_parser("buoy", help="Moored buoy and C-MAN observations")
    bu.add_argument("--station", "-s", default="", help="NDBC station, e.g. 41008")
    bu.add_argument("--near", default="", help="Position: '31.4,-80.9', DMS, or MGRS")
    bu.add_argument("--radius", "-r", type=float, default=200, help="nm (default 200)")
    bu.add_argument("--count", "-n", type=int, default=20)
    bu.set_defaults(func=cmd_buoy)

    sh = sub.add_parser("ship", help="Ship (VOS) surface observations")
    sh.add_argument("--near", default="", help="Position: '31.4,-80.9', DMS, or MGRS")
    sh.add_argument("--radius", "-r", type=float, default=300, help="nm (default 300)")
    sh.add_argument("--hours", type=int, default=2, help="hours back (1-24)")
    sh.add_argument("--count", "-n", type=int, default=30)
    sh.set_defaults(func=cmd_ship)

    ra = sub.add_parser("raob", help="Radiosonde sites with a sounding this cycle")
    ra.add_argument("--cycle", default="", help="Synoptic hour: 00, 06, 12, 18")
    ra.set_defaults(func=cmd_raob)

    st = sub.add_parser("status", help="Latest cycle on the wire, per feed")
    st.add_argument("--only", default="", help="Comma-separated filter, e.g. gfs,goes")
    st.set_defaults(func=cmd_status)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except Failure as e:
        print(f"\n{e}")
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
