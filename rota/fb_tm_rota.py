"""Bookkeeping for the Tropical Models page's background rota. No Qt.

The page (Specialty Plots › Tropical › Tropical Models) browses hurricane-
model charts -- HAFS-A/B, HWRF, HMON, storm nest or parent domain -- that are
ALREADY MADE, the way 📈 Charts browses a forecast fan. This module is the
part of that which can be tested without a window: what a product is called,
what the engine is asked for, what it said it made, and what to ask for next.

    index   <preview root>/_trop_models.json
            { key: { "latest": "2026091806", "latest_at": t,
                     "runs": { run: { "hours": {"6": path}, "stamps": {"6": t},
                                      "tried": {"12": t} } } } }
    key     "WP242026|hfsa|storm|mslp_wind10" -- the PRODUCT, never the hour
            window or the run: those are what is inside the record.

Freshness lives on disk, so relaunching the dev tree does not restart the
queue, and the run a frame belongs to is the one the ENGINE named on its
FAN_RUN line -- "latest" is a request, and only the child knows what it
resolved to (see products-should-already-be-made: a range is a request, not
a promise).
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
import json
import os
import re
import time

# The name is the look's epoch: a renderer change that must redraw frames already
# built gets a new name, and the old ledger's frames stop answering. v2: the storm
# star (2026-09-24) -- smaller, on the model's low instead of the box middle --
# plus pointed open-ended colorbars and a black 700-mb contour.
# Bump meso_wpac.FAN_LOOK with it, or the fan re-announces the old PNGs.
INDEX = "_trop_models_v2.json"

MODELS = (("HAFS-A", "hfsa"), ("HAFS-B", "hfsb"),
          ("HWRF", "hwrf"), ("HMON", "hmon"))
DOMAINS = (("Storm nest", "storm"), ("Parent (synoptic)", "parent"))
PRODUCTS = (
    ("Sfc MSLP + 10-m wind", "mslp_wind10"),
    ("Sfc MSLP + PWAT", "mslp_pwat"),
    ("Simulated radar + MSLP", "radar"),
    ("700-300 mb mean RH + Z500", "rh_700_300"),
    ("850/700-mb heights + 850 wind", "h850_700_wind"),
    ("850 vort + Z850/Z500 + wind", "vort"),
    ("Simulated IR", "sim_ir"),
    ("850-mb theta-e + MSLP", "thetae_850"),
    ("Surface CAPE + MSLP", "cape"),
    ("W-E cross section", "xsect"),
)
# The page's product accordions. Groups are presentation only.
CATALOG = (
    ("Surface", ("Sfc MSLP + 10-m wind", "Sfc MSLP + PWAT",
                 "Simulated radar + MSLP", "Simulated IR")),
    ("Upper air", ("850 vort + Z850/Z500 + wind",
                   "850/700-mb heights + 850 wind",
                   "700-300 mb mean RH + Z500")),
    ("Thermodynamic", ("850-mb theta-e + MSLP", "Surface CAPE + MSLP",
                       "W-E cross section")),
)
MAX_HOUR = 126
STEPS = ("3", "6", "12")
CHUNK = 8                  # hours per lane: ~2 min, so the grid lights in pieces
RETRY_S = 20 * 60          # an hour asked for and not made (not posted yet)
PROBE_S = 30 * 60          # how often a COMPLETE fan asks whether a new run is out
FAIL_S = (10 * 60, 30 * 60, 60 * 60)

_MODEL_KEY = dict(MODELS)
_DOMAIN_KEY = dict(DOMAINS)
_PRODUCT_KEY = dict(PRODUCTS)


def model_key(label):
    return _MODEL_KEY.get(label, "hfsa")


def domain_key(label):
    return _DOMAIN_KEY.get(label, "storm")


def product_key(label):
    return _PRODUCT_KEY.get(label, "mslp_wind10")


def group_of(label):
    for group, items in CATALOG:
        if label in items:
            return group
    return CATALOG[0][0]


def split_combo(text):
    """The launcher's model combo says 'HAFS-A' or 'HAFS-A-Parent'."""
    text = (text or "").strip()
    if text.endswith("-Parent"):
        return text[:-len("-Parent")], DOMAINS[1][0]
    return text, DOMAINS[0][0]


def join_combo(model_label, domain_label):
    return model_label + ("-Parent" if domain_key(domain_label) == "parent" else "")


def key(storm, model, domain, product):
    return "|".join((storm.upper(), model, domain, product))


def ladder(lo, hi, step):
    """The hours of a window on a model that posts every 3."""
    step = max(3, int(step) - int(step) % 3)
    lo = max(0, int(lo))
    lo += (-lo) % step
    return [h for h in range(lo, min(int(hi), MAX_HOUR) + 1, step)]


def command(python, script, storm, model, domain, product, run, hours):
    tok = model + ("-parent" if domain == "parent" else "")
    return [python, script, "fan", storm, tok, product, run or "latest",
            ",".join(str(h) for h in hours)]


# -- the index -------------------------------------------------------------
def _path(root):
    return os.path.join(root, INDEX)


def load(root):
    try:
        with open(_path(root), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(root, data):
    os.makedirs(root, exist_ok=True)
    tmp = _path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    os.replace(tmp, _path(root))


def _run(data, k, run):
    rec = data.setdefault(k, {})
    return rec.setdefault("runs", {}).setdefault(
        run, {"hours": {}, "stamps": {}, "tried": {}})


def note_run(root, k, run, asked_latest, now=None):
    """The child said which cycle it is rendering. When it was asked for
    'latest', that is news about what the latest IS."""
    if not re.fullmatch(r"\d{10}", run or ""):
        return
    data = load(root)
    _run(data, k, run)
    if asked_latest:
        rec = data[k]
        if run >= str(rec.get("latest") or ""):
            rec["latest"] = run
        rec["latest_at"] = now if now is not None else time.time()
    _save(root, data)


def register(root, k, run, hour, path, now=None):
    """One hour the engine reported, filed the moment it lands."""
    if not (re.fullmatch(r"\d{10}", run or "") and os.path.isfile(path)):
        return False
    data = load(root)
    r = _run(data, k, run)
    r["hours"][str(int(hour))] = os.path.abspath(path)
    r["stamps"][str(int(hour))] = now if now is not None else time.time()
    r["tried"].pop(str(int(hour)), None)
    _prune(data)
    _save(root, data)
    return True


def note_tried(root, k, run, hours, now=None):
    """Hours that were asked for and did not come back: held for RETRY_S so
    the rota does not ask NOMADS for an unposted hour every lap."""
    if not re.fullmatch(r"\d{10}", run or ""):
        return
    now = now if now is not None else time.time()
    data = load(root)
    r = _run(data, k, run)
    for h in hours:
        if str(int(h)) not in r["hours"]:
            r["tried"][str(int(h))] = now
    _save(root, data)


def _prune(data):
    """Runs whose frames the scratch sweep took are forgotten, newest kept."""
    for rec in data.values():
        runs = rec.get("runs") or {}
        for run in list(runs):
            hrs = runs[run].get("hours") or {}
            for h in [h for h, p in hrs.items() if not os.path.isfile(p)]:
                hrs.pop(h, None)
                (runs[run].get("stamps") or {}).pop(h, None)
            if not hrs and run != rec.get("latest"):
                runs.pop(run)


def lookup(root, k, run=None, data=None):
    """{run, hours: {int: path}, runs: [newest first], latest} for a product.
    run=None is 'Latest': the newest run that has anything to show."""
    data = load(root) if data is None else data
    rec = data.get(k) or {}
    runs = rec.get("runs") or {}

    def built(r):
        return {int(h): p for h, p in (runs.get(r, {}).get("hours") or {}).items()
                if os.path.isfile(p)}
    have = sorted((r for r in runs if built(r)), reverse=True)
    shown = run if run else (have[0] if have else None)
    return {"run": shown or "", "hours": built(shown) if shown else {},
            "runs": have, "latest": str(rec.get("latest") or "")}


def next_piece(root, k, hours, run=None, now=None, data=None, probe=True):
    """(run token, [hours]) to ask the engine for, or None when the product
    is current. run=None follows the newest cycle; a complete fan asks again
    every PROBE_S with its first hour, which costs one cycle listing when
    nothing is new (the hour is on disk and is announced, not rendered)."""
    now = now if now is not None else time.time()
    data = load(root) if data is None else data
    rec = data.get(k) or {}
    target = run or str(rec.get("latest") or "")
    if not target:
        return ("latest", list(hours[:CHUNK])) if hours else None
    r = (rec.get("runs") or {}).get(target) or {}
    have = {int(h) for h, p in (r.get("hours") or {}).items() if os.path.isfile(p)}
    tried = {int(h): t for h, t in (r.get("tried") or {}).items()}
    missing = [h for h in hours
               if h not in have
               and (h not in tried or now - tried[h] >= RETRY_S)]
    if missing:
        return (target, missing[:CHUNK])
    if (not run and probe and hours
            and now - float(rec.get("latest_at") or 0) >= PROBE_S):
        return ("latest", list(hours[:1]))
    return None


def cooldown(fails, k, now=None):
    """Bank a failure; returns how long this product sits out."""
    now = now if now is not None else time.time()
    n = fails.get(k, (0, 0.0))[0] + 1
    wait = FAIL_S[min(n, len(FAIL_S)) - 1]
    fails[k] = (n, now + wait)
    return wait


_FRAME = re.compile(r"^ANIM_FRAME (\d+) (\d+) (.+)$", re.M)
_RUN = re.compile(r"^FAN_RUN (\d{10})\s*$", re.M)


def frames_in(text):
    return [(int(h), p.strip()) for _i, h, p in _FRAME.findall(text or "")]


def run_in(text):
    m = _RUN.search(text or "")
    return m.group(1) if m else ""
