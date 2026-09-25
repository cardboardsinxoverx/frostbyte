"""fb_recipes.py — saved presets and scheduled batches, and where they live.

TWO THINGS, ONE STORE, BECAUSE THEY ANSWER THE SAME COMPLAINT: every product
has to be set up by hand, every time. They differ in what gets replayed.

  PRESET — a named snapshot of the picker state, replayed INTO THE GUI.
    "KFFC Skew-T, 12Z, GFS" restores the fields and arms the product; you press
    Generate. The app already saved and restored this state across launches
    (frostbyte_gui's _capture_ui_state / _restore_ui_state) for exactly one
    implicit slot -- last session's. A preset is that same snapshot, named, and
    with as many as you want.

  BATCH — a named list of RECORDED COMMAND LINES, replayed headless.
    Runs with no GUI, so cron or Task Scheduler can drive it (fb_batch.py).

  USER PRODUCTS ride in the same file: a name, a formula over model fields,
    a colormap, levels, units and a title (fb_user_products). This module
    only keeps their text; parsing and drawing them is fb_user_products'
    and forecast_maps' job.

WHY A BATCH RECORDS COMMANDS AND NOT PICKER STATE. Picker state only means
something to a running GUI: the argv for a run is assembled inside each
on_run_* handler by reading widgets. Replaying a batch from widget values would
mean booting the GUI headless and driving it, or re-implementing every
handler's argument assembly in a second place that then has to be kept in step.
Recording the argv the GUI actually spawned sidesteps both -- whatever the app
would have run at 0600 is exactly what runs at 0600.

The tradeoff, stated plainly: a recorded command is a snapshot of its
arguments. Products that fetch "the latest" (nearly all of them -- current
satellite scan, current model cycle) re-run correctly forever. One pinned to a
specific date or storm ID will keep asking for that same date or storm until
you re-record it. fb_batch reports a step that produced nothing rather than
failing silently, which is what that case looks like.

WHERE IT LIVES. `recipes.json`, beside settings.json in the user config dir.
Deliberately NOT inside settings.json: a scheduled batch is read by a separate
process while the GUI is running and merge-writing its own settings, and these
records are bulky enough to make hand-inspecting settings.json unpleasant.

Every read tolerates a missing, empty or corrupt file by returning empty
defaults -- a bad recipes.json must never be the reason the app won't start.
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
import sys
import tempfile

SCHEMA = 1

_PRESET_LIMIT = 200          # a guard against unbounded growth, not a UI limit
_BATCH_LIMIT = 50
_PRODUCT_LIMIT = 100         # user-defined Charts products (fb_user_products)


# ---------------------------------------------------------------------------
# Location
# ---------------------------------------------------------------------------
def config_dir():
    """The per-user config directory — the same one settings.json uses.

    frostbyte_gui._config_path() delegates here so the GUI and the headless
    batch runner can never disagree about where a user's files are.

    FROSTBYTE_CONFIG_DIR, when set, IS the directory (no "frostbyte" joined
    on): conftest points it at a throwaway one so the suite never reads the
    developer's saved pickers. fb_paths and fb_gpu inline this rule
    read-only, and honor the same variable.
    """
    d = os.path.expanduser(os.environ.get("FROSTBYTE_CONFIG_DIR", "").strip())
    if not d:
        if sys.platform.startswith("win"):
            base = os.environ.get("APPDATA") or os.path.expanduser("~")
        elif sys.platform == "darwin":
            base = os.path.join(os.path.expanduser("~"), "Library", "Application Support")
        else:
            base = os.environ.get("XDG_CONFIG_HOME") or \
                os.path.join(os.path.expanduser("~"), ".config")
        d = os.path.join(base, "frostbyte")
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        d = os.path.abspath(".")
    return d


def recipes_path():
    return os.path.join(config_dir(), "recipes.json")


# ---------------------------------------------------------------------------
# Load / save
# ---------------------------------------------------------------------------
def _empty():
    return {"schema": SCHEMA, "presets": [], "batches": [], "products": []}


def load():
    """The whole store. Never raises; a broken file reads as empty."""
    try:
        with open(recipes_path(), "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    out = _empty()
    if isinstance(data.get("presets"), list):
        out["presets"] = [p for p in data["presets"] if _valid_preset(p)]
    if isinstance(data.get("batches"), list):
        out["batches"] = [b for b in data["batches"] if _valid_batch(b)]
    if isinstance(data.get("products"), list):
        out["products"] = [p for p in data["products"] if _valid_product(p)]
    return out


def save(data):
    """Write the store atomically.

    Via a temp file + replace because cron can be reading this exact file while
    the GUI writes it; a half-written recipes.json would read as empty and lose
    every preset the user has.
    """
    path = recipes_path()
    payload = {"schema": SCHEMA,
               "presets": list(data.get("presets", []))[:_PRESET_LIMIT],
               "batches": list(data.get("batches", []))[:_BATCH_LIMIT],
               "products": list(data.get("products", []))[:_PRODUCT_LIMIT]}
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".recipes-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=1)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Validation — anything hand-edited or written by an older build passes through
# ---------------------------------------------------------------------------
def _valid_preset(p):
    return (isinstance(p, dict) and isinstance(p.get("name"), str)
            and p["name"].strip() and isinstance(p.get("ui_state"), dict))


def _valid_step(s):
    """A batch step is a title plus the argv to re-run."""
    if not isinstance(s, dict) or not isinstance(s.get("command"), list):
        return False
    return bool(s["command"]) and all(isinstance(a, str) for a in s["command"])


def _valid_batch(b):
    if not (isinstance(b, dict) and isinstance(b.get("name"), str)
            and b["name"].strip()):
        return False
    return isinstance(b.get("steps"), list) and all(_valid_step(s) for s in b["steps"])


def _valid_product(p):
    """A user product's SHAPE only. Whether its formula is safe and drawable
    is fb_user_products' question, asked again every time one is drawn --
    this store never runs anything, it only keeps text."""
    return (isinstance(p, dict) and isinstance(p.get("name"), str)
            and p["name"].strip() and isinstance(p.get("formula"), str)
            and p["formula"].strip())


# ---------------------------------------------------------------------------
# Presets
# ---------------------------------------------------------------------------
def list_presets():
    return load()["presets"]


def get_preset(name):
    for p in list_presets():
        if p["name"] == name:
            return p
    return None


def upsert_preset(name, ui_state, product=None):
    """Save (or overwrite) a preset. Returns the stored record.

    Overwrite-by-name rather than append: saving "Morning skew-T" twice should
    update it, not leave two entries a user has to tell apart.
    """
    name = str(name).strip()
    if not name:
        raise ValueError("a preset needs a name")
    data = load()
    record = {"name": name, "ui_state": ui_state, "product": product or ""}
    data["presets"] = [p for p in data["presets"] if p["name"] != name]
    data["presets"].insert(0, record)
    save(data)
    return record


def delete_preset(name):
    data = load()
    before = len(data["presets"])
    data["presets"] = [p for p in data["presets"] if p["name"] != name]
    save(data)
    return len(data["presets"]) != before


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------
def list_batches():
    return load()["batches"]


def get_batch(name):
    for b in list_batches():
        if b["name"] == name:
            return b
    return None


def upsert_batch(name, steps, schedule=None):
    """Save (or overwrite) a batch.

    `steps` is [{"title": str, "command": [argv]}]; `schedule` is None or
    {"hour": 0-23, "minute": 0-59}. The schedule is recorded here so the
    Manage dialog can show what is installed, but installing it is
    frostbyte_gui's job — this module never touches the system scheduler.
    """
    name = str(name).strip()
    if not name:
        raise ValueError("a batch needs a name")
    clean = [{"title": str(s.get("title") or "step"),
              "command": [str(a) for a in s["command"]]}
             for s in steps if _valid_step(s)]
    data = load()
    record = {"name": name, "steps": clean, "schedule": schedule}
    data["batches"] = [b for b in data["batches"] if b["name"] != name]
    data["batches"].insert(0, record)
    save(data)
    return record


def delete_batch(name):
    data = load()
    before = len(data["batches"])
    data["batches"] = [b for b in data["batches"] if b["name"] != name]
    save(data)
    return len(data["batches"]) != before


def set_batch_schedule(name, schedule):
    """Record (or clear) a batch's schedule. Returns False if there's no such
    batch — the caller should not then go install a scheduler entry."""
    b = get_batch(name)
    if b is None:
        return False
    upsert_batch(name, b["steps"], schedule)
    return True


def describe_schedule(schedule):
    """"daily at 06:00" / "not scheduled" — for the dialog and the CLI."""
    if not isinstance(schedule, dict):
        return "not scheduled"
    try:
        return "daily at {:02d}:{:02d}".format(int(schedule["hour"]),
                                               int(schedule["minute"]))
    except (KeyError, TypeError, ValueError):
        return "not scheduled"


# ---------------------------------------------------------------------------
# User-defined Charts products (validated by fb_user_products.save_product)
# ---------------------------------------------------------------------------
def list_products():
    return load()["products"]


def get_product(name):
    for p in list_products():
        if p["name"] == name:
            return p
    return None


def upsert_product(record, old_name=None):
    """Save (or overwrite by name) one product record. `old_name` is the name
    it was saved under before a rename, so renaming does not leave the old
    entry behind. Callers pass a record fb_user_products.validate cleaned."""
    if not _valid_product(record):
        raise ValueError("a product needs a name and a formula")
    record = dict(record)
    record["name"] = record["name"].strip()
    drop = {record["name"], str(old_name or "").strip()}
    data = load()
    data["products"] = [p for p in data["products"] if p["name"] not in drop]
    data["products"].insert(0, record)
    save(data)
    return record


def delete_product(name):
    data = load()
    before = len(data["products"])
    data["products"] = [p for p in data["products"] if p["name"] != name]
    save(data)
    return len(data["products"]) != before
