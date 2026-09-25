#!/usr/bin/env python3
"""Catalog of cities with a FrostByte 7-day broadcast poster — data-only module
(no heavy imports) so the GUI can build its pickers instantly and the renderer
can look a city up without importing anything that draws.

WHY THIS EXISTS. Adding a city used to mean editing FOUR places: the CITIES dict
in `state_maps/7dayrome.py`, a new `7day<city>.py` launcher, SCRIPT_FILES in
frostbyte_gui.py, and _CITY7DAY_KEYS in frostbyte_gui.py. That is fine for five
cities and untenable for a hundred — 400 edits and a hundred near-identical
launcher files, each one a chance to typo an ICAO or a timezone that only
surfaces when a user picks that city.

Now this file is the only place. Add an entry here and the city appears in the
picker, renders, and gets a discussion. The five original `7day<city>.py`
launchers still work — they are shipped filenames — but new cities do not need
one, because the GUI drives the shared engine with `--city <key>`.

ADDING A CITY
    "okc": {"title": "OKLAHOMA CITY, OK", "station": "KOKC",
            "lat": "35.4676", "lon": "-97.5164",
            "loc": "Oklahoma City", "state": "OK", "tz": "US/Central"},

    then run the check — it is fast and offline except for one optional lookup:
        python3 fb_cities.py --validate

    `station` must be a real METAR/ASOS id near the point (the poster reads its
    current observation), `tz` an IANA/pytz zone, and lat/lon strings — the
    renderer has always stored them as strings and several call sites still
    float() them at use, so changing that here would break them quietly.

WHAT THE VALIDATOR CATCHES, and why it is worth running: every one of these
fails SILENTLY for exactly one city, on someone else's machine, long after you
added it — a bad ICAO just means the poster has no current-conditions block, a
wrong timezone shifts every day label by hours, and a lat/lon that landed in the
wrong state points the whole forecast somewhere else.

TODO — NATIONAL COVERAGE (Evan, 2026-07-28)
    Only five cities ship today, all in GA/FL/MS. The plan is most of the US, so
    that a user anywhere can pick their own city rather than watching someone
    else's. Nothing about the code needs to change to get there — it is data
    entry into the dict above, in whatever batches suit.

    Sensible next pass: one anchor city per state (the primary metro / main
    ASOS), then fill in secondary markets where it is worth it. ~50 entries
    covers the country thinly but usefully; ~150 covers it properly.

    Known-good, already measured, so do NOT re-investigate:
      * BUFKIT sounding coverage is fine nationally — 12 spot checks including
        deliberately remote country (Marfa TX 7 km, Burns OR 8 km, Havre MT
        6 km, Ely NV 7 km); the worst were Rapid City SD 80 km and Dodge City
        KS 65 km, all inside fb_sounding's 250 km guard. Storm Ingredients will
        be honest essentially anywhere.
      * Throughput is a non-issue: users render one city on demand, so there is
        no batch run, no rate-limit exposure and no per-city cost to us.

    Cadence, so this does not turn into a chore:
      * After each batch, run `python3 fb_cities.py --validate` once. That is
        the whole per-city test — the mistakes are all static data errors.
      * Do NOT schedule per-city renders. Upstream breakage (NWS API,
        open-meteo, SPC) hits every city identically, so ONE canary city on a
        daily run covers all of them.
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

# key -> preset. `state` drives the picker grouping; `region` is the human name
# printed on the poster and defaults to the state's full name when omitted.
CITIES = {
    "rome": {"title": "ROME, GA", "station": "KRMG",
             "lat": "34.2570", "lon": "-85.1647",
             "loc": "Rome", "state": "GA", "tz": "US/Eastern"},
    "atlanta": {"title": "ATLANTA, GA", "station": "KATL",
                "lat": "33.7490", "lon": "-84.3880",
                "loc": "Atlanta", "state": "GA", "tz": "US/Eastern"},
    "savannah": {"title": "SAVANNAH, GA", "station": "KSAV",
                 "lat": "32.0809", "lon": "-81.0912",
                 "loc": "Savannah", "state": "GA", "tz": "US/Eastern"},
    "jax": {"title": "JACKSONVILLE, FL", "station": "KJAX",
            "lat": "30.4941", "lon": "-81.6879",
            "loc": "Jacksonville", "state": "FL", "tz": "US/Eastern"},
    "biloxi": {"title": "BILOXI, MS", "station": "KBIX",
               "lat": "30.3960", "lon": "-88.8853",
               "loc": "Biloxi", "state": "MS", "tz": "US/Central"},
    # Anchored on KTRI rather than on any one downtown: "Tri-Cities" is
    # Bristol/Johnson City/Kingsport, and the airport sits between the three,
    # so the forecast point belongs to the region instead of to one of them.
    "tricities": {"title": "TRI-CITIES, TN", "station": "KTRI",
                  "lat": "36.4797", "lon": "-82.3989",
                  "loc": "Tri-Cities", "state": "TN", "tz": "US/Eastern"},
    # --- NW Georgia batch (2026-08-03). Stations are the nearest ICAO that
    # actually reports a current METAR on api.weather.gov, checked at add time —
    # several in-town fields here (9A5 LaFayette, 4A4 Cedartown) have no obs.
    "summerville": {"title": "SUMMERVILLE, GA", "station": "KRMG",
                    "lat": "34.4806", "lon": "-85.3478",
                    "loc": "Summerville", "state": "GA", "tz": "US/Eastern"},
    "lafayette": {"title": "LAFAYETTE, GA", "station": "KCHA",
                  "lat": "34.7048", "lon": "-85.2816",
                  "loc": "LaFayette", "state": "GA", "tz": "US/Eastern"},
    "calhoun": {"title": "CALHOUN, GA", "station": "KCZL",
                "lat": "34.5023", "lon": "-84.9511",
                "loc": "Calhoun", "state": "GA", "tz": "US/Eastern"},
    "ringgold": {"title": "RINGGOLD, GA", "station": "KCHA",
                 "lat": "34.9159", "lon": "-85.1091",
                 "loc": "Ringgold", "state": "GA", "tz": "US/Eastern"},
    "cedartown": {"title": "CEDARTOWN, GA", "station": "KRMG",
                  "lat": "34.0110", "lon": "-85.2569",
                  "loc": "Cedartown", "state": "GA", "tz": "US/Eastern"},
    # --- NE Alabama batch (2026-08-03). KPYP (Centre), K8A1 (Guntersville),
    # K8A0 (Albertville) and even KGAD were all silent when checked, so Centre
    # leans on Fort Payne's field and Guntersville on Scottsboro's.
    "scottsboro": {"title": "SCOTTSBORO, AL", "station": "K4A6",
                   "lat": "34.6723", "lon": "-86.0341",
                   "loc": "Scottsboro", "state": "AL", "tz": "US/Central"},
    "fortpayne": {"title": "FORT PAYNE, AL", "station": "K4A9",
                  "lat": "34.4443", "lon": "-85.7197",
                  "loc": "Fort Payne", "state": "AL", "tz": "US/Central"},
    "centre": {"title": "CENTRE, AL", "station": "K4A9",
               "lat": "34.1520", "lon": "-85.6786",
               "loc": "Centre", "state": "AL", "tz": "US/Central"},
    "guntersville": {"title": "GUNTERSVILLE, AL", "station": "K4A6",
                     "lat": "34.3581", "lon": "-86.2947",
                     "loc": "Guntersville", "state": "AL", "tz": "US/Central"},
    # --- SE Tennessee batch (2026-08-03). Jasper is Marion County — west of
    # the Eastern/Central line, unlike Chattanooga and Cleveland. KAPT (Marion
    # County's own field) reports no obs, so Jasper reads KCHA.
    "chattanooga": {"title": "CHATTANOOGA, TN", "station": "KCHA",
                    "lat": "35.0456", "lon": "-85.3097",
                    "loc": "Chattanooga", "state": "TN", "tz": "US/Eastern"},
    "cleveland": {"title": "CLEVELAND, TN", "station": "KRZR",
                  "lat": "35.1595", "lon": "-84.8766",
                  "loc": "Cleveland", "state": "TN", "tz": "US/Eastern"},
    "jasper": {"title": "JASPER, TN", "station": "KCHA",
               "lat": "35.0745", "lon": "-85.6266",
               "loc": "Jasper", "state": "TN", "tz": "US/Central"},
}

STATE_NAMES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas",
    "CA": "California", "CO": "Colorado", "CT": "Connecticut",
    "DE": "Delaware", "DC": "District of Columbia", "FL": "Florida",
    "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky",
    "LA": "Louisiana", "ME": "Maine", "MD": "Maryland",
    "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana",
    "NE": "Nebraska", "NV": "Nevada", "NH": "New Hampshire",
    "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio",
    "OK": "Oklahoma", "OR": "Oregon", "PA": "Pennsylvania",
    "PR": "Puerto Rico", "RI": "Rhode Island", "SC": "South Carolina",
    "SD": "South Dakota", "TN": "Tennessee", "TX": "Texas", "UT": "Utah",
    "VT": "Vermont", "VA": "Virginia", "WA": "Washington",
    "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}


def region_of(key):
    """The human region printed on the poster (explicit `region`, else state)."""
    cfg = CITIES.get(key, {})
    return cfg.get("region") or STATE_NAMES.get(cfg.get("state", ""), "")


def preset(key):
    """The renderer's view of a city: `region` always filled in.

    7dayrome.py reads CITIES[key]["region"], so it is materialized here rather
    than stored on every entry — one less field to get wrong per city.
    """
    cfg = dict(CITIES[key])
    cfg.setdefault("region", region_of(key))
    return cfg


def label(key):
    """Picker label: 'Atlanta, GA'."""
    cfg = CITIES.get(key, {})
    return f"{cfg.get('loc', key)}, {cfg.get('state', '')}".strip(", ")


def states():
    """State codes that have at least one city, sorted."""
    return sorted({c.get("state", "") for c in CITIES.values() if c.get("state")})


def by_state(code):
    """[(key, label)] for one state, sorted by city name."""
    out = [(k, label(k)) for k, c in CITIES.items() if c.get("state") == code]
    return sorted(out, key=lambda t: t[1])


def find(label_or_key):
    """Resolve a picker label ('Atlanta, GA') or a key ('atlanta') to a key."""
    s = (label_or_key or "").strip()
    if s in CITIES:
        return s
    for k in CITIES:
        if label(k).lower() == s.lower():
            return k
    return None


# ===========================================================================
# validation
# ===========================================================================
def validate(check_sounding=True, verbose=True):
    """Check every entry. Returns a list of problem strings (empty == clean).

    Offline apart from the optional BUFKIT-site lookup, so it is cheap enough to
    run after every batch of additions.
    """
    problems = []

    def bad(key, msg):
        problems.append(f"{key}: {msg}")

    for key, cfg in sorted(CITIES.items()):
        for field in ("title", "station", "lat", "lon", "loc", "state", "tz"):
            if not str(cfg.get(field, "")).strip():
                bad(key, f"missing '{field}'")
        st = cfg.get("state", "")
        if st and st not in STATE_NAMES:
            bad(key, f"unknown state code {st!r}")

        try:
            lat, lon = float(cfg["lat"]), float(cfg["lon"])
        except (KeyError, TypeError, ValueError):
            bad(key, "lat/lon are not numeric")
            continue
        if not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
            bad(key, f"lat/lon out of range ({lat}, {lon})")
        # The commonest paste error, and it puts the city in the wrong ocean.
        if lon > 0:
            bad(key, f"longitude {lon} is positive — US longitudes are negative")

        stn = str(cfg.get("station", ""))
        if stn and not (len(stn) == 4 and stn.isalnum() and stn[0].isalpha()):
            bad(key, f"station {stn!r} does not look like a 4-char ICAO")

        tz = cfg.get("tz", "")
        if tz:
            try:
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(tz)
                except ImportError:
                    import pytz
                    pytz.timezone(tz)
            except Exception:                         # noqa: BLE001
                bad(key, f"timezone {tz!r} is not a real zone")

        title = str(cfg.get("title", ""))
        if st and not title.upper().endswith(f", {st}"):
            bad(key, f"title {title!r} should end with ', {st}'")

    if check_sounding:
        try:
            import fb_sounding
        except Exception:                             # noqa: BLE001
            if verbose:
                print("  (fb_sounding unavailable — skipped sounding check)")
        else:
            for key, cfg in sorted(CITIES.items()):
                try:
                    lat, lon = float(cfg["lat"]), float(cfg["lon"])
                except Exception:                     # noqa: BLE001
                    continue
                try:
                    sites = fb_sounding.nearest_sites(lat, lon, "hrrr", count=1)
                except Exception as e:                # noqa: BLE001
                    if verbose:
                        print(f"  ({key}: sounding lookup failed: {e})")
                    continue
                if not sites:
                    bad(key, "no BUFKIT sounding site within 250 km — the "
                             "Storm Ingredients block will be absent")
                elif sites[0][1] > 150:
                    # Not an error: it still verifies, but a sounding this far
                    # away can describe a different air mass, so say so.
                    if verbose:
                        print(f"  NOTE {key}: nearest sounding {sites[0][0]} is "
                              f"{sites[0][1]:.0f} km away")
    return problems


def main(argv=None):
    import argparse
    p = argparse.ArgumentParser(description="FrostByte city catalog")
    p.add_argument("--validate", action="store_true", help="check every entry")
    p.add_argument("--no-sounding", action="store_true",
                   help="skip the BUFKIT proximity check (fully offline)")
    p.add_argument("--list", action="store_true", help="print the catalog")
    a = p.parse_args(argv)

    if a.list or not a.validate:
        for st in states():
            print(f"{STATE_NAMES.get(st, st)} ({st})")
            for key, lbl in by_state(st):
                c = CITIES[key]
                print(f"    {key:<12} {lbl:<24} {c['station']:<5} "
                      f"{c['lat']:>9},{c['lon']:>10}  {c['tz']}")
        print(f"\n{len(CITIES)} cities in {len(states())} states")
        if not a.validate:
            return 0

    print("\nvalidating...")
    problems = validate(check_sounding=not a.no_sounding)
    if problems:
        print(f"\n{len(problems)} problem(s):")
        for p_ in problems:
            print(f"  ✗ {p_}")
        return 1
    print(f"  ✓ all {len(CITIES)} cities OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
