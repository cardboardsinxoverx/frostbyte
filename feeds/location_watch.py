"""FrostByte — Location Watch (threshold alerts for a saved point).

The second half of the point-and-click feature: save a named location with
threshold rules ("high temp > 95", "wind gust > 40", "precip > 1 in") and a
cron job checks each one against the latest NWS point forecast every so often,
firing a desktop notification the moment a rule crosses. State is kept so a
standing condition notifies once (on the false->true edge, plus a re-remind
after a cooldown), not every run.

Point forecast = api.weather.gov hourly grid (reused from forecast_meteogram),
so watches are CONUS/US only — a 404 marks the watch out-of-area.

Watched variables (evaluated over the next `hours` of the forecast):
  high_temp / low_temp   °F   max / min 2-m temperature
  heat_index / wind_chill °F  max / min apparent temperature
  wind / wind_gust       mph  max sustained / gust
  precip                 in   total QPF over the window
  pop                    %    max probability of precipitation

USAGE:
  location_watch.py add "Home" 33.64/-84.43 --rule "high_temp>95" --rule "precip>1"
  location_watch.py list
  location_watch.py remove "Home"
  location_watch.py check [--notify]        # the cron entry point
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
import uuid
import logging
import argparse
import subprocess
from datetime import datetime, timezone

import numpy as np

log = logging.getLogger("location_watch")

try:
    import fb_paths
    STORE = os.path.join(fb_paths.DATA_DIR, "watches.json")
except Exception:
    STORE = os.path.join("data", "watches.json")

REFIRE_HOURS = 18.0          # re-remind about a still-true rule after this long

# var -> (label, unit, reducer over the forecast window)
_KN2MPH = 1.15078
VARS = {
    'high_temp':  ("High temp", "°F",  lambda d: np.nanmax(d['tempF'])),
    'low_temp':   ("Low temp",  "°F",  lambda d: np.nanmin(d['tempF'])),
    'heat_index': ("Heat index", "°F", lambda d: np.nanmax(d['heat_index'])),
    'wind_chill': ("Wind chill", "°F", lambda d: np.nanmin(d['wind_chill'])),
    'wind':       ("Wind",      "mph", lambda d: np.nanmax(d['wind_speed']) * _KN2MPH),
    'wind_gust':  ("Wind gust", "mph", lambda d: np.nanmax(d['wind_gusts']) * _KN2MPH),
    'precip':     ("Precip",    "in",  lambda d: np.nansum(d['precip_in'])),
    'pop':        ("PoP",       "%",   lambda d: np.nanmax(d['probabilityOfPrecipitation'])),
}
_OPS = {'>': lambda a, b: a > b, '<': lambda a, b: a < b,
        '>=': lambda a, b: a >= b, '<=': lambda a, b: a <= b}
_RULE_RE = re.compile(r'^\s*(\w+)\s*(>=|<=|>|<)\s*(-?\d+\.?\d*)\s*$')


# ===========================================================================
# STORE
# ===========================================================================
def _load():
    if os.path.exists(STORE):
        try:
            with open(STORE) as f:
                return json.load(f)
        except Exception:                            # noqa: BLE001
            log.warning("watch store unreadable; starting fresh")
    return {"watches": []}


def _save(data):
    os.makedirs(os.path.dirname(STORE) or '.', exist_ok=True)
    tmp = STORE + ".tmp"
    with open(tmp, 'w') as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, STORE)


def parse_rule(text):
    """"high_temp>95" -> (var, op, value); raises ValueError on a bad rule."""
    m = _RULE_RE.match(text)
    if not m:
        raise ValueError(f"bad rule '{text}' (use e.g. high_temp>95)")
    var, op, val = m.group(1), m.group(2), float(m.group(3))
    if var not in VARS:
        raise ValueError(f"unknown variable '{var}' (one of: {', '.join(VARS)})")
    return var, op, val


def _rule_str(r):
    return f"{r['var']}{r['op']}{r['value']:g}"


def _rule_label(r):
    label, unit, _ = VARS[r['var']]
    return f"{label} {r['op']} {r['value']:g} {unit}".strip()


# ===========================================================================
# COMMANDS
# ===========================================================================
def add_watch(name, lat, lon, rules, hours=48):
    data = _load()
    watch = {
        "id": uuid.uuid4().hex[:8], "name": name,
        "lat": float(lat), "lon": float(lon), "hours": int(hours),
        "rules": [{"var": v, "op": o, "value": val} for (v, o, val) in rules],
        "state": {},          # rule_str -> {"fired": bool, "at": iso}
    }
    data["watches"].append(watch)
    _save(data)
    return watch


def remove_watch(key):
    data = _load()
    before = len(data["watches"])
    data["watches"] = [w for w in data["watches"]
                       if w["id"] != key and w["name"].lower() != key.lower()]
    _save(data)
    return before - len(data["watches"])


def list_watches():
    return _load()["watches"]


def _notify(title, body):
    """Best-effort desktop notification, on whichever OS this is.

    Was a bare notify-send call, which meant a Windows install ran the watch,
    decided an alert had fired, and then told nobody. fb_platform picks the
    right notifier (notify-send / osascript / PowerShell toast) and falls back
    to stdout so a cron or Task Scheduler log still records the alert.

    On Linux under cron this still needs DISPLAY/DBUS in the environment — the
    watch_locations.sh wrapper exports them."""
    try:
        import fb_platform
        fb_platform.notify(title, body)
    except Exception:                                # noqa: BLE001
        print(f"[notify] {title}: {body}", flush=True)


def _evaluate(watch, notify=False):
    """Fetch the point forecast for one watch and evaluate its rules. Returns a
    list of human-readable trigger strings that FIRED this run (edge or re-fire),
    updating the watch's per-rule state in place."""
    from forecast_meteogram import fetch_nws_forecast
    hours = int(watch.get("hours", 48))
    df = fetch_nws_forecast(watch["lat"], watch["lon"], hours)
    win = df.iloc[:hours]
    now = datetime.now(timezone.utc)
    state = watch.setdefault("state", {})
    fired = []
    for r in watch["rules"]:
        key = _rule_str(r)
        try:
            val = float(VARS[r['var']][2](win))
        except Exception:                            # noqa: BLE001
            continue
        cond = _OPS[r['op']](val, r['value'])
        prev = state.get(key, {})
        was = bool(prev.get("fired"))
        last_at = prev.get("at")
        cooled = True
        if last_at:
            try:
                cooled = (now - datetime.fromisoformat(last_at)).total_seconds() \
                    >= REFIRE_HOURS * 3600
            except Exception:                        # noqa: BLE001
                cooled = True
        if cond and (not was or cooled):
            unit = VARS[r['var']][1]
            msg = f"{_rule_label(r)}  (forecast {val:.0f} {unit} in {hours} h)"
            fired.append(msg)
            state[key] = {"fired": True, "at": now.isoformat()}
        elif cond:
            state[key] = {"fired": True, "at": last_at or now.isoformat()}
        else:
            state[key] = {"fired": False, "at": None}
    if fired and notify:
        _notify(f"FrostByte watch: {watch['name']}",
                "\n".join(fired) + f"\n({watch['lat']:.2f}, {watch['lon']:.2f})")
    return fired


def check_all(notify=False):
    data = _load()
    any_fired = False
    for w in data["watches"]:
        try:
            fired = _evaluate(w, notify=notify)
        except ValueError as e:                      # 404 out-of-area etc.
            print(f"  {w['name']}: skip ({e})", flush=True)
            continue
        except Exception as e:                       # noqa: BLE001
            print(f"  {w['name']}: error ({type(e).__name__}: {e})", flush=True)
            continue
        if fired:
            any_fired = True
            print(f"  {w['name']}: FIRED", flush=True)
            for f in fired:
                print(f"      • {f}", flush=True)
        else:
            print(f"  {w['name']}: ok (no thresholds crossed)", flush=True)
    _save(data)                                      # persist updated state
    return any_fired


# ===========================================================================
# CLI
# ===========================================================================
def _parse_latlon(s):
    parts = [p for p in re.split(r'[,/\s]+', s.strip()) if p]
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("location must be lat/lon, e.g. 33.64/-84.43")
    return float(parts[0]), float(parts[1])


def main(argv=None):
    p = argparse.ArgumentParser(description="FrostByte location watch / threshold alerts.")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="add a watched location")
    a.add_argument("name")
    a.add_argument("location", type=_parse_latlon, help="lat/lon, e.g. 33.64/-84.43")
    a.add_argument("--rule", action="append", default=[], dest="rules",
                   help="threshold rule, e.g. high_temp>95 (repeatable)")
    a.add_argument("--hours", type=int, default=48)

    r = sub.add_parser("remove", help="remove a watch by name or id")
    r.add_argument("key")

    sub.add_parser("list", help="list watches")
    sub.add_parser("vars", help="list available variables")

    c = sub.add_parser("check", help="evaluate all watches (cron entry point)")
    c.add_argument("--notify", action="store_true", help="send desktop notifications")

    args = p.parse_args(argv)

    if args.cmd == "add":
        if not args.rules:
            print("❌ at least one --rule is required", flush=True)
            sys.exit(2)
        try:
            rules = [parse_rule(t) for t in args.rules]
        except ValueError as e:
            print(f"❌ {e}", flush=True)
            sys.exit(2)
        w = add_watch(args.name, args.location[0], args.location[1], rules, args.hours)
        print(f"✅ Added watch '{w['name']}' [{w['id']}] at "
              f"{w['lat']:.3f},{w['lon']:.3f} — {len(w['rules'])} rule(s), {w['hours']} h")
    elif args.cmd == "remove":
        n = remove_watch(args.key)
        print(f"✅ Removed {n} watch(es)" if n else f"⚠ no watch matched '{args.key}'")
    elif args.cmd == "list":
        ws = list_watches()
        if not ws:
            print("(no watches)")
        for w in ws:
            rules = ", ".join(_rule_label(r) for r in w["rules"])
            print(f"  [{w['id']}] {w['name']:16s} {w['lat']:.3f},{w['lon']:.3f} "
                  f"({w['hours']} h)  {rules}")
    elif args.cmd == "vars":
        for v, (label, unit, _) in VARS.items():
            print(f"  {v:12s} {label} ({unit})")
    elif args.cmd == "check":
        fired = check_all(notify=args.notify)
        sys.exit(0 if not fired else 0)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
