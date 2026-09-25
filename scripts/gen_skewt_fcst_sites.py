"""Build skewt_fcst_sites.py from the live BUFKIT file listings on IEM's
mtarchive mirror, joined to airportsdata for coordinates and place names."""
import ast
import datetime
import os
import re
import sys

import airportsdata
import requests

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

OUT = _fb_sources.source("skewt_fcst_sites")

# mtarchive model dir -> (file prefix, availability letter)
MODELS = [("gfs", "gfs3", "G"), ("nam", "nam", "N"), ("nam4km", "nam4km", "4"),
          ("rap", "rap", "R"), ("hrrr", "hrrr", "H")]

STATE_ABBR = {
    'Alabama': 'AL', 'Alaska': 'AK', 'Arizona': 'AZ', 'Arkansas': 'AR',
    'California': 'CA', 'Colorado': 'CO', 'Connecticut': 'CT', 'Delaware': 'DE',
    'District of Columbia': 'DC', 'Florida': 'FL', 'Georgia': 'GA',
    'Hawaii': 'HI', 'Idaho': 'ID', 'Illinois': 'IL', 'Indiana': 'IN',
    'Iowa': 'IA', 'Kansas': 'KS', 'Kentucky': 'KY', 'Louisiana': 'LA',
    'Maine': 'ME', 'Maryland': 'MD', 'Massachusetts': 'MA', 'Michigan': 'MI',
    'Minnesota': 'MN', 'Mississippi': 'MS', 'Missouri': 'MO', 'Montana': 'MT',
    'Nebraska': 'NE', 'Nevada': 'NV', 'New Hampshire': 'NH', 'New Jersey': 'NJ',
    'New Mexico': 'NM', 'New York': 'NY', 'North Carolina': 'NC',
    'North Dakota': 'ND', 'Ohio': 'OH', 'Oklahoma': 'OK', 'Oregon': 'OR',
    'Pennsylvania': 'PA', 'Rhode Island': 'RI', 'South Carolina': 'SC',
    'South Dakota': 'SD', 'Tennessee': 'TN', 'Texas': 'TX', 'Utah': 'UT',
    'Vermont': 'VT', 'Virginia': 'VA', 'Washington': 'WA',
    'West Virginia': 'WV', 'Wisconsin': 'WI', 'Wyoming': 'WY',
    'Puerto Rico': 'PR', 'Virgin Islands': 'VI', 'Guam': 'GU',
    'American Samoa': 'AS', 'Northern Mariana Islands': 'MP',
    'Alberta': 'AB', 'British Columbia': 'BC', 'Manitoba': 'MB',
    'New Brunswick': 'NB', 'Newfoundland and Labrador': 'NL',
    'Northwest Territories': 'NT', 'Nova Scotia': 'NS', 'Nunavut': 'NU',
    'Ontario': 'ON', 'Prince Edward Island': 'PE', 'Quebec': 'QC',
    'Saskatchewan': 'SK', 'Yukon': 'YT',
}


def listing(cycle_url, prefix):
    r = requests.get(cycle_url, timeout=40)
    if r.status_code != 200:
        return set()
    return set(re.findall(rf'href="{prefix}_([^"]+)\.buf"', r.text))


def newest_cycle_ids():
    """{bufkit id: 'GN4RH' letters} from the newest cycle that has files."""
    now = datetime.datetime.now(datetime.timezone.utc)
    found = {}
    for back in range(0, 30):          # walk back hour by hour, ~1 day max
        t = now - datetime.timedelta(hours=back)
        base = f"https://mtarchive.geol.iastate.edu/{t:%Y/%m/%d}/bufkit/{t:%H}/"
        got = {}
        for sub, prefix, letter in MODELS:
            ids = listing(base + sub + "/", prefix)
            if ids:
                got[letter] = ids
        if not got:
            continue
        for letter, ids in got.items():
            for i in ids:
                found.setdefault(i, set()).add(letter)
        print(f"  {base}: " + ", ".join(f"{k}={len(v)}" for k, v in got.items()),
              file=sys.stderr)
        # GFS only runs 4x/day; keep walking back until we have it too
        if "G" in got and len(got) >= 4:
            break
    return {k: "".join(sorted(v, key="GN4RH".index)) for k, v in found.items()}


def existing_skewt_codes():
    with open(_fb_sources.source("skewt"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in ast.walk(tree):
        if (isinstance(node, ast.Assign)
                and any(getattr(t, "id", None) == "STATIONS" for t in node.targets)):
            return set(ast.literal_eval(node.value))
    return set()


def place(rec):
    city = (rec["city"] or rec["name"] or "").strip()
    sub = STATE_ABBR.get(rec["subd"], "")
    if rec["country"] in ("US", "CA") and sub:
        return f"{city}, {sub}" if city else sub
    if city and city.lower() != rec["country"].lower():
        return f"{city}, {rec['country']}"
    return f"{rec['name']}, {rec['country']}".strip(", ")


def main():
    print("fetching mtarchive listings…", file=sys.stderr)
    ids = newest_cycle_ids()
    print(f"{len(ids)} distinct bufkit ids", file=sys.stderr)
    ap = airportsdata.load("icao")
    skip = existing_skewt_codes()

    rows = {}                       # key -> (lat, lon, city, bufkit id, models)
    unresolved = []
    for bid, models in sorted(ids.items()):
        u = bid.upper()
        # A 4-char id is already an ICAO (KMSN, CYYZ, K13K); a 3-char one is a
        # US FAA identifier that needs the K back on (AKO -> KAKO) to look up.
        # The station code we key on is the ICAO minus a US K, matching how
        # skewt.py's own STATIONS dict is written.
        rec = ap.get(u) if len(u) == 4 else None
        if rec:
            key = u[1:] if u.startswith("K") else u
        elif len(u) == 3:
            rec, key = ap.get("K" + u), u
        else:
            rec, key = None, u
        if not rec:
            unresolved.append(bid)
            continue
        lat, lon = round(rec["lat"], 3), round(rec["lon"], 3)
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            unresolved.append(bid)
            continue
        if key in skip:
            continue
        prev = rows.get(key)
        # A site can be listed under both its 3-char FAA id and its 4-char
        # ICAO; keep the 4-char file (what IEM's API answers to) and union
        # the model availability.
        if prev:
            models = "".join(sorted(set(models) | set(prev[4]), key="GN4RH".index))
            if len(prev[3]) >= len(bid):
                rows[key] = prev[:4] + (models,)
                continue
        rows[key] = (lat, lon, place(rec), bid.upper(), models)

    print(f"{len(rows)} sites resolved, {len(unresolved)} unresolved",
          file=sys.stderr)
    write(rows, len(unresolved))


HEADER = '''"""Forecast (BUFKIT) sounding sites for skewt.py.

skewt.py ships a short hand-curated STATIONS list — the RAOB network plus a few
extras — because those are the sites that have *observed* soundings. Model
forecast soundings are a much wider net: NCEP writes BUFKIT profiles for every
site in the NWS BUFR station list, roughly {n} of them, and IEM mirrors the
files. Keeping that table inline in skewt.py would bury the plotting code, so
it lives here and skewt.py folds it in at import time (see merge_into()).

FORECAST_SITES maps the station code the GUI/CLI takes -> (lat, lon, place,
bufkit id, models). The bufkit id is the identifier in the file name
(gfs3_<id>.buf) and the one IEM's API keys on; the code is that id minus a
leading K for US sites, matching how skewt.py's own STATIONS dict is keyed.
`models` is which models carry the site: G=GFS, N=NAM, 4=NAM 4km nest, R=RAP,
H=HRRR.

These are FORECAST-only sites — most have no radiosonde, so an observed request
for one will (correctly) come back empty. The GUI's map picker only shows them
when the Skew-T type is set to Forecast.

Regenerate with scripts/gen_skewt_fcst_sites.py (reads the live mtarchive
listings and joins airportsdata for coordinates). Snapshot: {date}.
"""
'''


def write(rows, n_unresolved):
    lines = [HEADER.format(n=len(rows),
                           date=datetime.date.today().isoformat()),
             "", "FORECAST_SITES = {"]
    # group by first letter of the code for readability
    group = None
    for key in sorted(rows):
        lat, lon, city, bid, models = rows[key]
        if key[0] != group:
            group = key[0]
            lines.append(f"    # --- {group} ---")
        lines.append(f"    {key!r}: ({lat}, {lon}, {city!r}, {bid!r}, {models!r}),")
    lines.append("}")
    lines.append(BODY)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"wrote {OUT}", file=sys.stderr)


BODY = '''

# Framing for the GUI's map picker: 1300+ dots don't fit one useful view, so
# the picker offers these windows. Ordered — CONUS first, the catch-all last.
MAP_REGIONS = {
    'CONUS':               (-126.0, -66.0, 23.5, 50.0),
    'Alaska':              (-174.0, -128.0, 51.0, 72.0),
    'Hawaii & Pacific':    (-179.0, -153.0, 15.0, 30.0),
    'Canada':              (-142.0, -51.0, 41.0, 72.0),
    'Mexico & Caribbean':  (-119.0, -58.0, 5.0, 33.0),
    'Rest of world':       (-180.0, 180.0, -90.0, 90.0),
}

MODEL_LETTERS = {'gfs': 'G', 'gfsm': 'G', 'nam': 'N', 'namm': '4',
                 'rap': 'R', 'hrrr': 'H'}


def bufkit_id(code):
    """The BUFKIT file/API identifier for a station code, or None."""
    row = FORECAST_SITES.get(code)
    return row[3] if row else None


def has_model(code, model):
    """True if `model` (skewt.py's CLI spelling) carries this site. Unknown
    codes answer True — the caller's fetch is the real authority; this is only
    used to warn early."""
    row = FORECAST_SITES.get(code)
    if not row:
        return True
    return MODEL_LETTERS.get(model.lower(), '') in row[4]


def merge_into(stations, nws_stations, icao_locations):
    """Fold the forecast sites into skewt.py's three lookup dicts. Existing
    (observed) entries always win — FFC's BUFKIT profile is KATL, and the
    hand-curated mapping already says so."""
    for code, (lat, lon, city, bid, _models) in FORECAST_SITES.items():
        stations.setdefault(code, (lat, lon))
        nws_stations.setdefault(code, bid)
        icao_locations.setdefault(bid, city)
    return stations, nws_stations, icao_locations
'''


if __name__ == "__main__":
    main()
