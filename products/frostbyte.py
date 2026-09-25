#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
Standalone Command-Line Weather Tool.

This script provides various weather utilities, converted from a Discord bot.
It includes METAR/TAF/Alert fetchers, a meteogram generator, NWS forecast
retrieval, time conversion, and unit conversion.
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

# Section 1: Imports
# Only what the text commands use. This file used to import cartopy,
# geopandas, metpy, siphon, astropy, scipy and a dozen more at module scope --
# leftovers from before the meteogram and radar moved out to obs_meteogram.py
# and radar_mrms.py -- which cost every `metar`/`taf`/`utc` the GUI spawns
# about two seconds and ~280 MB before it printed a line. The meteogram
# command imports its own plotting stack when it runs.
import argparse
from datetime import datetime, timedelta, timezone
import logging
import math
import re
import sys
import time
from zoneinfo import ZoneInfo

import requests


# Section 2: Logging Configuration
# INFO, not DEBUG: at DEBUG the root logger printed every urllib3 connection
# line into the job card along with the answer.
logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s %(message)s')

# Section 3: Constants
# api.weather.gov asks every caller to identify itself; a bare python-requests
# agent is what its CDN throttles first. Nominatim's usage policy asks the same.
USER_AGENT = 'FrostByte/1.0 (weather workstation CLI)'
NWS_HEADERS = {'User-Agent': USER_AGENT}

# Section 4: Locally Defined Commands

# --- AWC fetch helper (shared by the METAR and TAF commands) ---
# AWC's gateway drops the occasional 502/503 that clears on the next request:
# a station with a perfectly good report on the ADDS page can fail one call and
# fetch fine a second later. Ride out those transients instead of handing the
# user a "no data" error for a station that has some.
_AWC_RETRY_STATUS = {500, 502, 503, 504}
_AWC_HEADERS = {'User-Agent': 'FrostbyteForecastTool/1.0'}

def _awc_get(url, tries=3, timeout=15, pause=1.5):
    """GET an AWC endpoint, retrying gateway errors and connection drops."""
    for attempt in range(1, tries + 1):
        last = attempt == tries
        try:
            response = requests.get(url, timeout=timeout, headers=_AWC_HEADERS)
            # On the last try hand back whatever came, 5xx included, so the
            # caller's raise_for_status still reports the real status.
            if last or response.status_code not in _AWC_RETRY_STATUS:
                return response
            reason = f"HTTP {response.status_code}"
        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout) as e:
            if last:
                raise
            reason = e.__class__.__name__
        logging.debug(f"AWC request failed ({reason}); retrying "
                      f"({attempt}/{tries - 1}) in {pause:.1f}s: {url}")
        time.sleep(pause)

# --- METAR Command ---
def get_metar(icao, hoursback=0, format='json'):
    try:
        metar_url = f'https://aviationweather.gov/api/data/metar?ids={icao}&format={format}&hours={hoursback}'
        response = _awc_get(metar_url)
        response.raise_for_status()
        json_data = response.json()

        if not json_data:
            raise ValueError(f"No METAR data found for {icao}.")

        raw_metars = [entry['rawOb'] for entry in json_data]
        return raw_metars

    except requests.exceptions.RequestException as e:
        raise Exception(f"Network error fetching METAR data for {icao} (Server may be down): {e}")
    except (KeyError, ValueError) as e:
        raise Exception(f"Error parsing METAR data for {icao}: {e}")

def run_metar(args):
    """Fetches and prints METAR data."""
    airport_code = args.airport_code.upper()
    hoursback = args.hours if args.hours is not None else (args.hoursback or 0)
    try:
        raw_metars = get_metar(airport_code, hoursback)
        
        print(f"--- METAR for {airport_code} ---")
        if hoursback > 0:
            print(f"--- Last {hoursback} Hours ---")
            for i, raw_metar in enumerate(raw_metars):
                print(f"Observation {i+1}:\n{raw_metar}\n")
        else:
            print(f"{raw_metars[0]}\n")
        logging.info(f"METAR requested for {airport_code} (hoursback={hoursback})")
    except Exception as e:
        print(f"Error fetching METAR: {e}")

# --- Meteogram Command ---
# The observed-METAR meteogram now lives in its own standalone script,
# obs_meteogram.py (FrostByte tropical_wpac styling: title plate + emblem
# badge header, cyan GLASS_ACCENT panel outlines). This thin wrapper keeps
# the `frostbyte.py meteogram ICAO HOURS` command working.
def run_meteogram(args):
    """Delegates meteogram generation to the standalone obs_meteogram module."""
    try:
        from obs_meteogram import generate_meteogram
    except ImportError as e:
        print("Could not import obs_meteogram.py — make sure it sits next to "
              f"frostbyte.py. ({e})")
        return
    generate_meteogram(args.icao, args.hoursback)

# --- TAF Command ---
# Source: NWS Aviation Weather Center (ADDS/AWC) API — free, no key (same API
# the METAR fetch uses). Replaces the old CheckWX call, which needed a paid key.
def get_taf(icao):
    url = f"https://aviationweather.gov/api/data/taf?ids={icao}&format=json"
    try:
        response = _awc_get(url)
        response.raise_for_status()
        # A station with no current TAF returns 204/empty body, not JSON.
        if response.status_code == 204 or not response.text.strip():
            raise ValueError(f"No TAF data found for {icao}")
        data = response.json()
        if data and data[0].get("rawTAF"):
            return data[0]["rawTAF"]
        raise ValueError(f"No TAF data found for {icao}")
    except requests.exceptions.RequestException as e:
        raise Exception(f"Error fetching TAF data for {icao} from AWC: {e}")
    except (KeyError, IndexError, ValueError) as e:
        raise Exception(f"Error parsing TAF data for {icao} from AWC: {e}")

# Change groups that begin a new block: FM<DDHHMM>, BECMG, TEMPO, and
# PROB30/PROB40 -- the last of which can itself head a "PROB30 TEMPO" group.
_TAF_GROUP = r'PROB\d\d(?:\s+TEMPO)?|TEMPO|BECMG|FM\d{6}'
# The lookbehind sits ahead of the space so "PROB30 TEMPO" stays one group, and
# splitting on a space keeps station ids that merely contain "FM" (KFMY, KFMH)
# from being torn in half.
_TAF_SPLIT = re.compile(r'(?<!PROB\d\d) (?=' + _TAF_GROUP + r')')
_TAF_HEAD = re.compile(_TAF_GROUP)

def run_taf(args):
    airport_code = args.airport_code.upper()
    try:
        raw_taf = " ".join(get_taf(airport_code).split())

        print(f"--- TAF for {airport_code} ---")
        for group in _TAF_SPLIT.split(raw_taf):
            if not group.strip():
                continue
            head = _TAF_HEAD.match(group)
            print(f"\n--- {head.group(0) if head else 'Initial'} ---")
            body = group[head.end():].strip() if head else group.strip()
            if body:
                print(body)
    except Exception as e:
        print(f"Sorry, there was an error fetching the TAF for {airport_code}: {e}")

# --- SIGMETs & AIRMETs Command ---
# Source: NWS Aviation Weather Center (ADDS/AWC) API — free, no key. These are
# *area* products (polygons), so "alerts for an airport" means: fetch every
# active AIR/SIGMET and keep the ones whose polygon contains the station point
# (point-in-polygon). The companion map view is airsigmet_map.py. CheckWX (the
# old source) gated these behind a paid tier, so free keys 404'd.
AWC_DATA_BASE = "https://aviationweather.gov/api/data"


def _get_station_lonlat(icao):
    """Return (lon, lat) for an ICAO. Uses the AWC stationinfo endpoint (works
    even when the field has no current METAR), falling back to the METAR feed."""
    try:
        r = requests.get(f"{AWC_DATA_BASE}/stationinfo?ids={icao}&format=json", timeout=15)
        r.raise_for_status()
        data = r.json()
        if data:
            return float(data[0]["lon"]), float(data[0]["lat"])
    except Exception:
        pass
    try:
        r = requests.get(f"{AWC_DATA_BASE}/metar?ids={icao}&format=json", timeout=15)
        r.raise_for_status()
        data = r.json()
        if data:
            return float(data[0]["lon"]), float(data[0]["lat"])
    except Exception:
        pass
    return None


def _fmt_awc_epoch(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime('%d/%H%MZ')
    except Exception:
        return "N/A"


def get_aviation_weather_alerts(icao):
    """Fetch active AIRMETs/SIGMETs (domestic + international) from AWC and return
    the ones whose polygon contains the station point. Each entry also carries a
    centroid distance so callers can list the nearest features when none overlap."""
    from matplotlib.path import Path as MplPath

    loc = _get_station_lonlat(icao)
    if loc is None:
        raise Exception(f"Could not resolve coordinates for {icao} "
                        f"(unknown ICAO or AWC lookup failed).")
    lon0, lat0 = loc

    alerts, nearby = [], []
    for feed in ("airsigmet", "isigmet"):
        try:
            r = requests.get(f"{AWC_DATA_BASE}/{feed}?format=json", timeout=20)
            r.raise_for_status()
            data = r.json()
        except requests.exceptions.RequestException as e:
            raise Exception(f"Error fetching {feed} from AWC: {e}")
        for rec in data or []:
            coords = rec.get("coords") or []
            pts = []
            for p in coords:
                try:
                    pts.append((float(p["lon"]), float(p["lat"])))
                except (KeyError, TypeError, ValueError):
                    continue
            if len(pts) < 3:
                continue
            kind = rec.get("airSigmetType", "SIGMET") if feed == "airsigmet" else "SIGMET"
            entry = {
                "type": kind,
                "hazard": rec.get("hazard") or "N/A",
                "valid_from": _fmt_awc_epoch(rec.get("validTimeFrom")),
                "valid_to": _fmt_awc_epoch(rec.get("validTimeTo")),
                "raw_text": (rec.get("rawAirSigmet") if feed == "airsigmet"
                             else rec.get("rawSigmet")) or "N/A",
            }
            if MplPath(pts).contains_point((lon0, lat0)):
                alerts.append(entry)
            else:
                clon = sum(x for x, _ in pts) / len(pts)
                clat = sum(y for _, y in pts) / len(pts)
                # rough great-circle-ish distance in nm (equirectangular approx)
                dx = (clon - lon0) * math.cos(math.radians(lat0))
                dist_nm = math.hypot(dx, clat - lat0) * 60.0
                entry["dist_nm"] = dist_nm
                nearby.append(entry)
    nearby.sort(key=lambda e: e["dist_nm"])
    return alerts, nearby


def run_mets(args):
    airport_code = args.airport_code.upper()
    try:
        alerts, nearby = get_aviation_weather_alerts(airport_code)
        print(f"--- AIRMETs / SIGMETs affecting {airport_code} (source: NWS AWC) ---")
        if not alerts:
            print(f"\nNo active AIRMETs or SIGMETs over {airport_code}.")
            if nearby:
                print("\nNearest active features:")
                for e in nearby[:3]:
                    print(f"  • {e['type']} {e['hazard']} — ~{e['dist_nm']:.0f} nm "
                          f"(valid {e['valid_from']}–{e['valid_to']})")
            return
        for alert in alerts:
            header = f"{alert['type']} — {alert['hazard']}"
            print(f"\n--- {header} ---")
            print(f"Valid: {alert['valid_from']} – {alert['valid_to']}")
            print(f"{alert['raw_text']}")
            print("-" * (len(header) + 4))
    except Exception as e:
        print(f"Error fetching aviation weather alerts for {airport_code}: {e}")

# Radar moved to radar_mrms.py (self-rendered NOAA MRMS; replaced the old
# third-party tempest.aos.wisc.edu GIF fetch).

# --- Alerts Command ---
def run_alerts(args):
    state_abbr = args.state_abbr.upper()
    try:
        alerts_url = f"https://api.weather.gov/alerts/active?area={state_abbr}"
        response = requests.get(alerts_url, timeout=10, headers=NWS_HEADERS)
        response.raise_for_status()
        alerts_data = response.json()
        
        filtered_alerts = [
            alert for alert in alerts_data.get('features', [])
            if alert.get('properties') and alert['properties'].get('event') and alert['properties'].get('severity')
        ]
        
        if filtered_alerts:
            print(f"--- Active Weather Alerts for {state_abbr} ---")
            for alert in filtered_alerts:
                properties = alert['properties']
                print(f"\n--- {properties['headline']} ---")
                
                cleaned_area_desc = "".join(properties['areaDesc']).split(";")
                cleaned_area_desc = [area.strip() for area in cleaned_area_desc if area.strip()]
                area_desc = ", ".join(cleaned_area_desc)
                
                print(f"Event: {properties.get('event', 'N/A')}")
                print(f"Severity: {properties.get('severity', 'N/A')}")
                print(f"Area: {area_desc}")
                print(f"Description: {properties.get('description', 'N/A')}")
                print("-" * (len(properties['headline']) + 8))
        else:
            print(f"No weather alerts found for {state_abbr}.")
    except Exception as e:
        print(f"Error fetching alerts: {e}")

# --- Forecast Command ---
# Plain synchronous requests: this was an `async def` run under asyncio.run()
# that awaited two aiohttp calls and then made a blocking requests.get anyway,
# so the event loop bought nothing.
_FORECAST_POINTS = {
    "KATL": (33.6367, -84.4281), "KJFK": (40.6398, -73.7789),
    "KBIX": (30.4103, -88.9261), "KVQQ": (30.2264, -81.8878),
    "KVPC": (34.1561, -84.7983), "KRMG": (34.4956, -85.2214),
    "KMGE": (33.9131, -84.5197), "KGPT": (30.4075, -89.0753),
    "KPIT": (40.4915, -80.2329), "KSGJ": (34.25, -84.95),
    "KPEZ": (40.3073, -75.6192), "KNSE": (30.72247, -87.02390),
    "KTPA": (27.9755, -82.5332), "30184": (34.1561, -84.7983),
    "30303": (33.7525, -84.3922),
}


def _geocode(query):
    """(lat, lon) for a city or US ZIP via Nominatim, or None.

    ZIPs used to go to GeoNames as username=freeuser -- a shared account whose
    daily quota is gone by morning, so ZIP lookups mostly failed. Nominatim's
    structured postalcode search answers them without a key."""
    from geopy.geocoders import Nominatim
    geolocator = Nominatim(user_agent=USER_AGENT, timeout=10)
    if query.isdigit() and len(query) == 5:
        loc = geolocator.geocode({"postalcode": query}, country_codes="us")
    else:
        loc = geolocator.geocode(query)
    return (loc.latitude, loc.longitude) if loc else None


def run_forecast(args):
    location = args.location
    try:
        lat, lon = None, None
        if '/' in location:
            try:
                lat, lon = map(float, location.split('/'))
            except ValueError:
                print("Invalid lat/lon format. Use 'lat/lon' (e.g., '34.05/-118.25').")
                return
        elif location.upper() in _FORECAST_POINTS:
            lat, lon = _FORECAST_POINTS[location.upper()]
        else:
            try:
                found = _geocode(location)
            except Exception as e:
                logging.info(f"geocode failed for {location!r}: {e}")
                found = None
            if not found:
                what = "ZIP code" if location.isdigit() else "location"
                print(f"Could not find {what}: {location}. Try a city name (e.g., 'Cartersville, GA'), ZIP code, ICAO code, or lat/lon.")
                return
            lat, lon = found

        nws_zone_url = f"https://api.weather.gov/points/{lat:.4f},{lon:.4f}"
        response = requests.get(nws_zone_url, timeout=10, headers=NWS_HEADERS)
        if response.status_code != 200:
            print("Could not retrieve weather zone for this location "
                  "(api.weather.gov covers the US and its territories only).")
            return
        zone_ref = (response.json().get('properties') or {}).get('forecastZone')
        if not zone_ref:
            print("No NWS forecast zone covers this location.")
            return
        zone_id = zone_ref.rstrip('/').split('/')[-1]
        state_code = zone_id[:2].lower()
        zone_code = zone_id.lower()

        forecast_url = f"https://tgftp.nws.noaa.gov/data/forecasts/zone/{state_code}/{zone_code}.txt"
        response_forecast = requests.get(forecast_url, timeout=10, headers=NWS_HEADERS)
        if response_forecast.status_code != 200:
            print(f"Could not retrieve forecast for zone {zone_id}.")
            return

        forecast_text = response_forecast.text

        print(f"--- Weather Forecast for {location.title()} (Zone: {zone_id}) ---")
        print(forecast_text)

    except Exception as e:
        print(f"An error occurred: {str(e)}")

# --- Time Command ---
US_TIMEZONES = {
    "Hawaii": "Pacific/Honolulu", "Alaska": "America/Anchorage",
    "Pacific": "America/Los_Angeles", "Mountain": "America/Denver",
    "Central": "America/Chicago", "Eastern": "America/New_York"
}
INTERNATIONAL_TIMEZONES = {
    "London": "Europe/London", "Berlin": "Europe/Berlin",
    "Tokyo": "Asia/Tokyo", "Sydney": "Australia/Sydney",
    "Tehran (Iran)": "Asia/Tehran", "Jerusalem (Israel)": "Asia/Jerusalem",
    "Moscow": "Europe/Moscow", "Beijing": "Asia/Shanghai"
}


def _utc_offset_str(dt):
    """'UTC', 'UTC-4', 'UTC+3:30' for a tz-aware datetime. Minutes only when
    non-zero, because several zones (Tehran, Kabul, Chatham) are not on the hour."""
    total = int((dt.utcoffset() or timedelta(0)).total_seconds())
    if total == 0:
        return "UTC"
    h, m = divmod(abs(total) // 60, 60)
    return f"UTC{'+' if total > 0 else '-'}{h}" + (f":{m:02d}" if m else "")


def run_worldtimes(args):
    print("--- World Times ---")
    utc_now = datetime.now(timezone.utc)

    # --- ZULU ---------------------------------------------------------------------
    # Zulu is UTC and has no seasonal shift, ever. That is worth stating on the face
    # of the tool rather than leaving implied, because the usual way to get it wrong
    # is to read a London clock as the reference: the UK is on GMT (= UTC) only from
    # late October to late March and on BST (UTC+1) the rest of the year. Every zone
    # below therefore carries its CURRENT offset, and any zone actually sitting on
    # 00:00 right now is marked -- so London earns the mark in winter and loses it in
    # summer, which is the whole point.
    cycle = utc_now.replace(minute=0, second=0, microsecond=0)
    cycle = cycle.replace(hour=(cycle.hour // 6) * 6)
    nxt = cycle + timedelta(hours=6)
    to_next = int((nxt - utc_now).total_seconds())

    # Derive the label column from the longest label actually present, so adding a
    # city to either dict above can't quietly break the alignment.
    w = max(len(n) for n in (*US_TIMEZONES, *INTERNATIONAL_TIMEZONES, "Synoptic cycle"))

    zulu_dtg = f"{utc_now:%d/%H%MZ}"
    cycle_txt = f"{cycle:%d/%H}Z"
    next_txt = (f"next {nxt:%d/%H}Z in "
                f"{to_next // 3600:02d}:{to_next % 3600 // 60:02d}")

    print()
    print("ZULU / UTC")
    print(f"  {'Zulu':<{w}} {zulu_dtg:<12}"
          f"({utc_now:%a %d %b %Y}, {utc_now:%H:%M:%S}Z)")
    print(f"  {'DTG':<{w}} {utc_now:%Y%m%d%H}")
    print(f"  {'Synoptic cycle':<{w}} {cycle_txt:<12}{next_txt}")

    for heading, zones in (("US", US_TIMEZONES),
                           ("INTERNATIONAL", INTERNATIONAL_TIMEZONES)):
        print()
        print(heading)
        for name, tz_name in zones.items():
            local = utc_now.astimezone(ZoneInfo(tz_name))
            off = _utc_offset_str(local)
            print(f"  {name:<{w}} {local:%H:%M:%S}  {local.tzname():<5} {off:<8}"
                  .rstrip() + ("  = Zulu" if off == "UTC" else ""))

# --- Convert Command ---
# The table moved to fb_units.py so the GUI can read the unit list without
# importing this module (and with it cartopy, geopandas and matplotlib) just to
# populate two combo boxes. Rebuilt from per-unit factors there, so every pair
# inside a category now works -- `convert 1013 mb pa` used to answer
# "Unsupported conversion" for a conversion that plainly is supported.
from fb_units import conversion_factors


def _is_number(tok):
    try:
        float(tok)
        return True
    except (TypeError, ValueError):
        return False


def run_convert(args_list):
    # The horsepower/torque modes are selected by a leading '1' or '2', which
    # collided with every conversion whose VALUE is 1: `convert 1 nm ft` read
    # the 1 as "mode 1" and then died trying to parse 'nm' as horsepower. The
    # modes now require their remaining two arguments to be numbers, so a mode
    # selector and a value of 1 can be told apart.
    mode = (args_list[0] if len(args_list) == 3
            and _is_number(args_list[1]) and _is_number(args_list[2]) else None)
    try:
        if mode == '1':
            hp, rpm = float(args_list[1]), float(args_list[2])
            torque = conversion_factors["HP_TO_TORQUE"](hp, rpm)
            print("--- Conversion Result ---")
            print(f"Horsepower: {hp} HP")
            print(f"RPM: {rpm} RPM")
            print(f"Torque: {torque:.4f} lb-ft")
        elif mode == '2':
            torque, rpm = float(args_list[1]), float(args_list[2])
            hp = conversion_factors["TORQUE_TO_HP"](torque, rpm)
            print("--- Conversion Result ---")
            print(f"Torque: {torque} lb-ft")
            print(f"RPM: {rpm} RPM")
            print(f"Horsepower: {hp:.4f} HP")
        elif len(args_list) == 3:
            import fb_units
            value, from_unit, to_unit = args_list
            try:
                # fb_units.convert says WHICH unit it did not recognize and
                # what else lives in that category; the old branch answered
                # "Unsupported conversion or units" for every failure, which
                # never told you which half was wrong.
                converted_value = fb_units.convert(value, from_unit, to_unit)
            except ValueError as e:
                print(f"{e}")
                return
            frm, to = fb_units._norm(from_unit), fb_units._norm(to_unit)
            print("--- Conversion Result ---")
            print(f"Original Value: {float(value)} {frm} ({fb_units.label(frm)})")
            print(f"Converted Value: {converted_value:.4f} {to} ({fb_units.label(to)})")
        else:
            print("Invalid conversion format. Use: <value> <from_unit> <to_unit> OR 1 <hp> <rpm> OR 2 <torque> <rpm>")
    except Exception as e:
        print(f"Error during conversion: {e}")


# Section 5: Main execution
def main():
    parser = argparse.ArgumentParser(
        description="Standalone Weather Bot Script",
        formatter_class=argparse.RawTextHelpFormatter
    )
    subparsers = parser.add_subparsers(dest="command", required=True, help="The command to run.")

    metar_parser = subparsers.add_parser('metar', help='Fetches METAR for an airport.')
    metar_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')
    # History reads either way: positionally, matching `meteogram ICAO HOURS`,
    # or as --hoursback, which the GUI and older scripts already pass. The
    # positional wins if somebody supplies both.
    metar_parser.add_argument('hours', type=int, nargs='?', default=None,
                              help='Hours of previous METARs (default: 0 for latest).')
    metar_parser.add_argument('--hoursback', type=int, default=None,
                              help='Same as HOURS; kept for existing scripts.')

    meteo_parser = subparsers.add_parser('meteogram', help='Generates a meteogram for an airport.')
    meteo_parser.add_argument('icao', type=str, help='ICAO airport code (e.g., KFFC).')
    meteo_parser.add_argument('hoursback', type=int, help='Number of hours of history to show (e.g., 72).')

    taf_parser = subparsers.add_parser('taf', help='Fetches TAF for an airport.')
    taf_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')

    mets_parser = subparsers.add_parser('mets', help='Fetches AIRMETs/SIGMETs for an airport.')
    mets_parser.add_argument('airport_code', type=str, help='ICAO airport code (e.g., KATL).')

    alerts_parser = subparsers.add_parser('alerts', help='Fetches NWS alerts for a state.')
    alerts_parser.add_argument('state_abbr', type=str, help='Two-letter state abbreviation (e.g., GA, FL, MT).')

    forecast_parser = subparsers.add_parser('forecast', help='Fetches NWS zone forecast.')
    forecast_parser.add_argument('location', type=str, help="Location query (ICAO, ZIP, 'City, ST', or 'lat/lon').")

    utc_parser = subparsers.add_parser('utc', help='Shows current times in various time zones.')

    convert_parser = subparsers.add_parser('convert', help='Converts units.')
    convert_parser.add_argument('args', nargs='+', help='Arguments for conversion.')

    args = parser.parse_args()

    try:
        if args.command == 'metar':
            run_metar(args)
        elif args.command == 'meteogram':
            run_meteogram(args)
        elif args.command == 'taf':
            run_taf(args)
        elif args.command == 'mets':
            run_mets(args)
        elif args.command == 'alerts':
            run_alerts(args)
        elif args.command == 'forecast':
            run_forecast(args)
        elif args.command == 'utc':
            run_worldtimes(args)
        elif args.command == 'convert':
            run_convert(args.args)
    except Exception as e:
        logging.error(f"Failed to run command '{args.command}': {e}", exc_info=True)
        print(f"An error occurred: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
