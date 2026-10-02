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
  location_watch.py alerts [--kinds Warning,Watch] [--severities Extreme]
                           [--events "Tornado Watch,Heat Advisory"] [--on|--off]

NWS ALERTS. Separately from the rules, any active NWS warning / watch /
advisory whose area covers a watched point raises a notification once (see
check_alerts). Which ones is the user's choice (`alerts`); by default every
Warning plus the Tornado, Severe Thunderstorm and Flash Flood watches.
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
from datetime import datetime, timedelta, timezone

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


def _notify(title, body, urgency="normal"):
    """Best-effort desktop notification, on whichever OS this is.

    Was a bare notify-send call, which meant a Windows install ran the watch,
    decided an alert had fired, and then told nobody. fb_platform picks the
    right notifier (notify-send / osascript / PowerShell toast) and falls back
    to stdout so a cron or Task Scheduler log still records the alert.

    On Linux under cron this still needs DISPLAY/DBUS in the environment — the
    watch_locations.sh wrapper exports them."""
    try:
        import fb_platform
        fb_platform.notify(title, body, urgency=urgency)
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
# NWS ALERTS AT A WATCHED POINT
# ===========================================================================
# A threshold rule is the app's own reading of a forecast; a Tornado Warning
# over the same point is the NWS saying it outright, and it should not wait
# for an hourly cron. The GUI's once-a-minute heartbeat calls alerts_tick()
# (scheduled to ALERTS_POLL_S, a no-op with no watches saved); the cron `check` runs
# check_alerts() too, so an app that is closed still hears about it hourly.
# Both share the seen-file, so one alert notifies once whichever gets there.
ALERTS_POLL_S = 90

# What an event IS, read off its name: "Tornado Warning" -> "Warning".
ALERT_KINDS = ("Warning", "Watch", "Advisory", "Statement", "Emergency")
ALERT_SEVERITIES = ("Extreme", "Severe", "Moderate", "Minor")

# Warnings of every kind, plus the three watches that mean "be ready to act
# within the hour". Advisories (Heat, Wind, Frost...) are opt-in: at a
# desktop they are a steady drip, and a notifier that cries wolf is muted.
DEFAULT_ALERT_PREFS = {
    "enabled": True,
    "kinds": ["Warning"],
    "severities": [],
    "events": ["Tornado Watch", "Severe Thunderstorm Watch",
               "Flash Flood Watch"],
}

_SEEN_KEEP_S = 7 * 86400          # forget an id with no usable expiry after this
_next_alert_poll = [0.0]          # monotonic time alerts_tick is next due


def _seen_path():
    """Next to the watch file, whatever STORE is at call time."""
    return os.path.join(os.path.dirname(STORE) or ".", "watch_alerts_seen.json")


def _load_seen():
    try:
        with open(_seen_path()) as f:
            doc = json.load(f)
        if isinstance(doc.get("seen"), dict):
            return doc
    except Exception:                                # noqa: BLE001
        pass
    return {"seen": {}}


def _save_seen(doc):
    path = _seen_path()
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, 'w') as f:
        json.dump(doc, f, indent=2)
    os.replace(tmp, path)


def _parse_iso(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except Exception:                                # noqa: BLE001
        return None


def _prune_seen(seen, now):
    """Drop ids whose alert has run out (a day's grace, so a late update that
    still references one is recognised as a continuation), or that carry no
    usable expiry and are a week old."""
    for aid in list(seen):
        rec = seen[aid] or {}
        exp = _parse_iso(rec.get("expires"))
        first = _parse_iso(rec.get("at"))
        if exp is not None:
            if (now - exp).total_seconds() > 86400:
                del seen[aid]
        elif first is None or (now - first).total_seconds() > _SEEN_KEEP_S:
            del seen[aid]


def alert_kind(event):
    """"Tornado Warning" -> "Warning"; "Special Weather Statement" ->
    "Statement"; anything without one of ALERT_KINDS in it -> "Other"."""
    words = str(event or "").split()
    for k in ALERT_KINDS:
        if k in words:
            return k
    return "Other"


def alert_prefs(data=None):
    """The saved alert choices, filled out with the defaults for anything not
    saved. Lives in the watch store, beside the watches it applies to."""
    data = _load() if data is None else data
    saved = data.get("alert_prefs") or {}
    prefs = {k: (list(v) if isinstance(v, list) else v)
             for k, v in DEFAULT_ALERT_PREFS.items()}
    for k in prefs:
        if k in saved:
            prefs[k] = saved[k]
    prefs["enabled"] = bool(prefs["enabled"])
    for k in ("kinds", "severities", "events"):
        prefs[k] = [str(x).strip() for x in (prefs[k] or []) if str(x).strip()]
    return prefs


def set_alert_prefs(enabled=None, kinds=None, severities=None, events=None,
                    reset=False):
    """Change the alert choices; arguments left None keep what is saved.
    Unknown kinds or severities raise ValueError rather than being saved as
    a filter that can never match."""
    data = _load()
    prefs = dict(DEFAULT_ALERT_PREFS) if reset else alert_prefs(data)
    if kinds is not None:
        bad = [k for k in kinds if k not in ALERT_KINDS]
        if bad:
            raise ValueError(f"unknown kind(s) {bad} (one of: {', '.join(ALERT_KINDS)})")
        prefs["kinds"] = list(kinds)
    if severities is not None:
        sev = [str(s).strip().title() for s in severities]
        bad = [s for s in sev if s not in ALERT_SEVERITIES]
        if bad:
            raise ValueError(f"unknown severity {bad} "
                             f"(one of: {', '.join(ALERT_SEVERITIES)})")
        prefs["severities"] = sev
    if events is not None:
        prefs["events"] = [str(e).strip() for e in events if str(e).strip()]
    if enabled is not None:
        prefs["enabled"] = bool(enabled)
    data["alert_prefs"] = prefs
    _save(data)
    return alert_prefs(data)


def alert_wanted(alert, prefs):
    """Does this alert pass the user's choices? Any one of: its kind is
    chosen, its NWS severity is chosen, or it is named outright."""
    event = alert.get("event") or ""
    if event.lower() in {e.lower() for e in prefs.get("events") or []}:
        return True
    if alert_kind(event) in (prefs.get("kinds") or []):
        return True
    sev = str(alert.get("severity") or "").strip().title()
    return bool(sev) and sev in (prefs.get("severities") or [])


def _alert_urgency(alert):
    # A critical notify-send stays on screen until dismissed: right for a
    # Tornado Warning, wrong for a Frost Advisory.
    sev = str(alert.get("severity") or "").strip().title()
    return ("critical" if alert_kind(alert.get("event")) == "Warning"
            and sev in ("Extreme", "Severe") else "normal")


def check_alerts(notify=False, now=None):
    """Poll the NWS for active alerts at every watched point and return the
    ones that are NEW this run, as [(alert, [watch names])].

    New means: wanted by the prefs, and an id never seen before. An update
    that references an id already seen, for the same event, is a continuation
    (an extended or re-worded warning) and is recorded without a second
    notification. A point whose poll fails is skipped, not counted as quiet.
    No watches, or alerts switched off, means no request at all."""
    data = _load()
    watches = data.get("watches") or []
    if not watches:
        return []
    prefs = alert_prefs(data)
    if not prefs["enabled"]:
        return []
    import fb_alerts_live as AL
    now = now or datetime.now(timezone.utc)
    doc = _load_seen()
    seen = doc["seen"]
    new = {}                      # id -> (alert, [watch names]), first-seen order
    polled = False
    for w in watches:
        alerts = AL.point_alerts(w["lat"], w["lon"])
        if alerts is None:
            continue
        polled = True
        for a in alerts:
            aid = a.get("id")
            if not aid or not alert_wanted(a, prefs):
                continue
            if aid in new:
                if w["name"] not in new[aid][1]:
                    new[aid][1].append(w["name"])
                continue
            if aid in seen:
                continue
            rec = {"event": a["event"], "expires": a.get("expires") or None,
                   "at": now.isoformat()}
            if any((seen.get(r) or {}).get("event") == a["event"]
                   for r in a.get("references") or []):
                seen[aid] = rec           # continuation: remember, stay quiet
                continue
            seen[aid] = rec
            new[aid] = (a, [w["name"]])
    if not polled:
        return []
    _prune_seen(seen, now)
    # Recorded BEFORE notifying: a notifier that throws must not turn one
    # Tornado Warning into a notification every 90 seconds.
    _save_seen(doc)
    fired = list(new.values())
    if notify:
        for a, names in fired:
            line = AL.summarize([a])[0]
            _notify(f"FrostByte: {a['event']} — {', '.join(names)}",
                    line, urgency=_alert_urgency(a))
    return fired


STORM_REFIRE_S = 20 * 60          # the same cell at the same place, again


def storm_alerts(icao, valid_iso, threats, notify=True, now=None):
    """FrostByte's own radar threats to the saved places
    (nexrad_storms.threats, kept on each storm volume as "threats"): a
    rotating cell whose timing zone covers a watched point. One
    notification per (radar, place, cell), again when the kind escalates
    (mesocyclone -> rotation -> TVS -> debris) or STORM_REFIRE_S later
    while it still holds. Returns the threats fired. Quiet with alerts
    off, and without watches at all."""
    if not threats:
        return []
    data = _load()
    if not (data.get("watches") or []):
        return []
    if not alert_prefs(data)["enabled"]:
        return []
    from nexrad_storms import THREAT_RANK, THREAT_WORDS
    now = now or datetime.now(timezone.utc)
    doc = _load_seen()
    seen = doc["seen"]
    fired = []
    for t in threats:
        kind = t.get("kind")
        if kind not in THREAT_RANK:
            continue
        key = f"storm:{icao}:{t.get('place')}:{t.get('cell')}"
        rec = seen.get(key) or {}
        last = _parse_iso(rec.get("at")) if rec.get("at") else None
        due = (last is None
               or THREAT_RANK[kind] > int(rec.get("rank") or 0)
               or (now - last).total_seconds() >= STORM_REFIRE_S)
        if not due:
            continue
        seen[key] = {"event": f"storm {kind}", "rank": THREAT_RANK[kind],
                     "at": now.isoformat(), "expires":
                     (now + timedelta(seconds=STORM_REFIRE_S)).isoformat()}
        fired.append(t)
    if not fired:
        return []
    _save_seen(doc)
    if notify:
        for t in fired:
            eta = t.get("eta_min") or 0.0
            when = ""
            at = _parse_iso(t.get("at")) if t.get("at") else None
            if at is not None:
                when = f" ({at.strftime('%H:%MZ')})"
            head = ("now" if eta <= 0.5
                    else f"in {int(round(eta))} min{when}")
            body = (f"{icao} cell {t.get('cell')}: "
                    f"{THREAT_WORDS[t['kind']]}, reaching {t.get('place')} "
                    f"{head}, {t.get('miss_km', 0):.0f} km off its track")
            _notify(f"FrostByte radar: {THREAT_WORDS[t['kind']]} — "
                    f"{t.get('place')}", body,
                    urgency="critical" if t["kind"] in ("tds", "tvs")
                    else "normal")
    return fired


def alerts_tick(notify=True, force=False):
    """The heartbeat's entry point: poll on an ALERTS_POLL_S schedule, and
    only while watches exist. Returns what check_alerts returns, or None when
    it was not yet due. Blocking network I/O -- call it off the GUI thread.

    The schedule advances by ALERTS_POLL_S from the last DUE time, not the
    last poll, so a once-a-minute heartbeat polls 120 s, 60 s, 120 s... apart
    -- 90 s on average -- instead of every other tick. A heartbeat that fell
    far behind (a suspended laptop) restarts the schedule rather than
    polling in a burst to catch up."""
    import time
    t = time.monotonic()
    if not force and t < _next_alert_poll[0]:
        return None
    due = _next_alert_poll[0] + ALERTS_POLL_S
    _next_alert_poll[0] = due if due > t else t + ALERTS_POLL_S
    return check_alerts(notify=notify)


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

    al = sub.add_parser("alerts", help="show or set which NWS alerts notify")
    al.add_argument("--kinds", help=f"comma list of {', '.join(ALERT_KINDS)}")
    al.add_argument("--severities",
                    help=f"comma list of {', '.join(ALERT_SEVERITIES)}")
    al.add_argument("--events", help='comma list of event names, e.g. '
                                     '"Tornado Watch,Heat Advisory"')
    onoff = al.add_mutually_exclusive_group()
    onoff.add_argument("--on", dest="enabled", action="store_const", const=True)
    onoff.add_argument("--off", dest="enabled", action="store_const", const=False)
    al.add_argument("--reset", action="store_true", help="back to the defaults")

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
        for a, names in check_alerts(notify=args.notify):
            print(f"  NWS: {a['headline'] or a['event']}  [{', '.join(names)}]",
                  flush=True)
        sys.exit(0 if not fired else 0)
    elif args.cmd == "alerts":
        def _split(s):
            return None if s is None else [x.strip() for x in s.split(",")
                                           if x.strip()]
        try:
            prefs = set_alert_prefs(
                enabled=args.enabled, kinds=_split(args.kinds),
                severities=_split(args.severities), events=_split(args.events),
                reset=args.reset) if (
                args.reset or args.enabled is not None
                or any(v is not None for v in
                       (args.kinds, args.severities, args.events))) \
                else alert_prefs()
        except ValueError as e:
            print(f"❌ {e}", flush=True)
            sys.exit(2)
        print(f"  NWS alerts: {'on' if prefs['enabled'] else 'off'}")
        print(f"  kinds:      {', '.join(prefs['kinds']) or '—'}")
        print(f"  severities: {', '.join(prefs['severities']) or '—'}")
        print(f"  events:     {', '.join(prefs['events']) or '—'}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, force=True, stream=sys.stdout,
                        format='%(asctime)s %(levelname)s %(message)s')
    main()
