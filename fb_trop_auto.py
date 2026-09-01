#!/usr/bin/env python3
"""fb_trop_auto.py — what the Tropical tab should build next, and what it
should leave alone.

THE POINT. The tropical products are the ones you want already made. A cone,
a spaghetti plot and a shear map each cost a fetch and a minute or two, and
the storm they describe moves on a six-hour advisory cycle — so the honest
schedule for them is "constantly, in the background", not "when Evan clicks
Generate and then waits". This module decides that schedule; the GUI's
_trop_auto_tick runs one item of it at a time in its own subprocess (the same
shape as the globe's auto-refresh, for the same reason: a render in the GUI's
own interpreter contends with the GUI).

WHAT IT COVERS. Every live cyclone worldwide — NHC's basins and the JTWC ones
both — gets its tracker, its shear/intensity diagnostics, its AI discussion
and, in the NHC basins, its recon plot. Every basin gets its genesis outlook,
its shear map, its SST and its wave field. That is the whole Tropical tab bar
two rows: the meso models (a GRIB download per storm per cycle, too heavy to
run unasked) and bathymetry (there is no default location to render).

WHY A LEDGER AND NOT JUST MTIMES. Freshness is read off the output tree
first, because that is the truth and it survives a restart for free: a cone
rendered twenty minutes ago is a cone, whoever made it — the watch scripts,
a hand click, or the last run of this. But an mtime alone cannot answer for
a product that legitimately renders NOTHING. Aircraft Recon on a storm no
plane has flown writes no file and exits 0; so does a tracker for a storm
with nothing posted yet. On an mtime-only rule those retry on every launch
forever — which, in a dev tree that gets relaunched twenty times an hour, is
a permanent background load and (for the discussion row) a permanent bill.
So every ATTEMPT is recorded too, and a key that was tried recently is not
tried again, file or no file.

Nothing here imports Qt or touches a widget: it is a pure function of the
storm list, the clock and the output tree, which is what makes it testable.
"""
import glob
import json
import logging
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone

try:
    import fb_paths
except ImportError:                                    # noqa: BLE001
    fb_paths = None

log = logging.getLogger("fb_trop_auto")

# How old a product may get before it is worth rebuilding. These are not
# arbitrary: they are the cadence of the data underneath.
#
#   TRACK/DIAG   NHC and JTWC warn every six hours, with intermediate
#                advisories in between; three hours keeps a cone within one
#                intermediate of current without rebuilding on every tick.
#   BASIN        The genesis outlook and the shear map ride the same
#                six-hour synoptic cycle.
#   SLOW         SST is a daily analysis and a season ACE curve moves once a
#                day; rebuilding either hourly buys nothing.
#   DISCUSSION   Costs real money per run (Claude, plus two vision calls for
#                the microwave and infrared reads). Twice a day per storm is
#                enough to keep it useful and is a bill Evan agreed to.
REFRESH_TRACK_S = 3 * 3600
REFRESH_DIAG_S = 6 * 3600
REFRESH_BASIN_S = 6 * 3600
REFRESH_SLOW_S = 12 * 3600
REFRESH_DISCUSSION_S = 12 * 3600

# After a run that produced nothing this planner can see, how long before the
# key is offered again. Success is held off for the product's own refresh
# window; a failure gets a shorter leash so a dropped connection costs one
# cycle rather than half a day — but still long enough that relaunching the
# GUI does not re-fire it.
RETRY_FAIL_S = 45 * 60

# How often to ask the feeds what is alive. A cyclone that forms an hour into
# a session has to join the schedule on its own, or leaving the app open all
# day quietly means building yesterday's storms; and a feed that was down at
# launch must not cost the whole session. Half an hour is well inside the
# advisory cycle, and a failed read is retried much sooner than that.
STORMS_REFRESH_S = 30 * 60
STORMS_RETRY_S = 5 * 60

# The basins that always get environment products, whether or not anything is
# spinning in them — genesis outlooks and shear maps are how you see the storm
# that has not formed yet.
STANDING_BASINS = ("AL", "EP", "WP")

# ATCF basin -> the per-basin script family each product uses. CP is NHC's
# Central Pacific: it shares the E. Pacific scripts, exactly as the GUI's own
# handlers route it.
_BASIN_SLUG = {"AL": "atl", "EP": "epac", "CP": "epac", "WP": "wpac"}

# Which storm rows the auto-build covers. Meso Model and Bathymetry are
# deliberately absent — see the module docstring.
STORM_ROWS = ("track", "diag", "discussion", "recon")
BASIN_ROWS = ("outlook", "shear", "sst", "waves", "ace")


class Job:
    """One thing to build: what to run, and what proves it is already done."""

    __slots__ = ("key", "label", "row", "argv", "globs", "refresh_s",
                 "priority")

    def __init__(self, key, label, row, argv, globs, refresh_s, priority):
        self.key = key
        self.label = label
        self.row = row
        self.argv = list(argv)
        self.globs = list(globs)
        self.refresh_s = refresh_s
        self.priority = priority

    def __repr__(self):                                # pragma: no cover
        return f"<Job {self.key} {' '.join(self.argv[1:])}>"

    def prepare(self):
        """Create the output folders this job's argv writes into.

        Called by the runner immediately before the process starts, never by
        plan(). Planning runs on every heartbeat and mostly decides to do
        nothing; creating a dated folder per product per tick would fill the
        output tree with empty directories for products nobody built.
        """
        for arg in self.argv[1:]:
            d = os.path.dirname(str(arg))
            if d and os.path.isabs(d):
                try:
                    os.makedirs(d, exist_ok=True)
                except OSError as e:                   # noqa: BLE001
                    log.warning("could not create %s (%s)", d, e)
        return self


# --------------------------------------------------------------------------
# the ledger
# --------------------------------------------------------------------------
def ledger_path():
    """Where the attempt record lives. Beside the caches rather than in the
    output tree: it is bookkeeping about the tree, not a product."""
    root = (fb_paths.CACHE_DIR if fb_paths is not None
            else os.path.join(tempfile.gettempdir(), "frostbyte-cache"))
    return os.path.join(root, "trop_auto.json")


class Ledger:
    """When each key was last ATTEMPTED, and whether it worked.

    Persisted as one small JSON file so the answer survives the process. A
    corrupt or unreadable file is treated as an empty one — losing the record
    costs one extra round of builds, while refusing to start over it would
    cost the whole feature.
    """

    def __init__(self, path=None):
        self.path = path or ledger_path()
        self.entries = {}
        self.load()

    def load(self):
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and isinstance(data.get("keys"), dict):
                self.entries = {k: v for k, v in data["keys"].items()
                                if isinstance(v, dict)}
        except (OSError, ValueError):
            self.entries = {}
        return self

    def save(self):
        """Write the record. Atomic, because the app can be closed mid-write
        and a half-written ledger reads as no ledger at all."""
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"keys": self.entries}, fh, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except OSError as e:                           # noqa: BLE001
            log.debug("ledger not saved (%s)", e)
        return self

    def record(self, key, ok, now=None):
        self.entries[key] = {"t": float(now if now is not None else time.time()),
                             "ok": bool(ok)}
        return self.save()

    def held_until(self, job, now):
        """When `job` may next be attempted, from the attempt record alone.

        A successful attempt holds the key for the product's own refresh
        window; a failed one for the shorter fail leash. Returns 0.0 for a key
        that has never been tried.
        """
        ent = self.entries.get(job.key)
        if not isinstance(ent, dict):
            return 0.0
        try:
            when = float(ent.get("t") or 0.0)
        except (TypeError, ValueError):
            return 0.0
        if when > now + 86400:
            # A clock that ran backwards (or a ledger copied from another
            # machine) would otherwise hold a key for years. Distrust it.
            return 0.0
        hold = job.refresh_s if ent.get("ok") else RETRY_FAIL_S
        return when + hold

    def forget(self, keys=None):
        """Drop entries — all of them, or one collection. This is what the
        'build everything now' path uses instead of reaching into the file."""
        if keys is None:
            self.entries = {}
        else:
            for k in keys:
                self.entries.pop(k, None)
        return self.save()

    def prune(self, live_keys, now=None):
        """Forget keys nothing plans for any more, so last season's storms do
        not accumulate in the file forever."""
        now = time.time() if now is None else now
        live = set(live_keys)
        keep = {}
        for k, v in self.entries.items():
            if k in live:
                keep[k] = v
                continue
            try:
                when = float(v.get("t") or 0.0)
            except (AttributeError, TypeError, ValueError):
                continue
            if now - when < 14 * 86400:
                keep[k] = v                # a storm can go quiet and come back
        changed = keep != self.entries
        self.entries = keep
        return self.save() if changed else self


# --------------------------------------------------------------------------
# freshness, read off the output tree
# --------------------------------------------------------------------------
def output_root():
    return (fb_paths.OUTPUT_DIR if fb_paths is not None
            else os.path.join(os.getcwd(), "output"))


def track_globs(slug, sid):
    """What proves the SPAGHETTI run happened for `sid` — and only that.

    This used to be "any .png under the basin folder carrying this id", on
    the theory that a tracker run writes a whole family of files so any of
    them will do. It is wrong in the one direction that matters: the Storm
    Tracker row's OTHER product (Marine Key Messages) writes marine_<id>_*.png
    into the same folder, and tc_shear_closeup writes <id>_shear_closeup_*.png
    beside it. Either one made the tracker look freshly built when it had
    never been built at all — and on the live tree that is not hypothetical:
    AL052026 had two marine plots and no tracker, and the planner skipped it.

    So match the three families a spaghetti run actually produces, and let a
    marine plot speak only for itself.
    """
    fam = (f"*{sid}*consensus_cone*.png",
           f"*{sid}*_tracks_*.png",
           f"*{sid}*track_guidance*.png")
    return [os.path.join(f"tropical_{slug}", d, pat)
            for d in ("*", os.path.join("*", "*")) for pat in fam]


def newest_match(globs, root=None):
    """Newest mtime among files matching any of `globs` under the output root,
    or 0.0. Patterns are relative to that root."""
    root = root or output_root()
    best = 0.0
    for pat in globs or ():
        for path in glob.iglob(os.path.join(root, pat)):
            try:
                mt = os.path.getmtime(path)
            except OSError:
                continue
            if mt > best:
                best = mt
    return best


def due(job, now, ledger=None, root=None):
    """Should `job` run right now?

    Two independent brakes, and either one holds it: a fresh enough file on
    disk, or a recent attempt. The file is checked first because it is the
    stronger claim — it does not matter who rendered the cone, only that a
    current one exists.
    """
    if newest_match(job.globs, root) > now - job.refresh_s:
        return False
    if ledger is not None and ledger.held_until(job, now) > now:
        return False
    return True


def age_of(job, now, root=None):
    """Seconds since `job`'s newest output, or a large number when there is
    none. Used only to order what is already due."""
    mt = newest_match(job.globs, root)
    return (now - mt) if mt else 1e12


# --------------------------------------------------------------------------
# the storm list
# --------------------------------------------------------------------------
def normalize_storms(storms):
    """Coerce whatever the feeds returned into [(sid, name, vmax_kt)].

    tc_discussion.list_active_storms_worldwide() and sat_tcweb.active_storms()
    disagree about case, about key names and about how much of the id they
    carry ('wp092026', 'WP092026', 'wp092026invest'). Both shapes land here
    and come out as one: a full uppercase ATCF id, or dropped.
    """
    out, seen = [], set()
    for s in storms or ():
        if not isinstance(s, dict):
            continue
        raw = str(s.get("id") or "").strip()
        m = re.match(r"^([A-Za-z]{2})(\d{2})(\d{4})", raw)
        if not m:
            continue
        sid = "".join(m.groups()).upper()
        if sid in seen:
            continue
        seen.add(sid)
        vmax = s.get("vmax_kt", s.get("vmax"))
        try:
            vmax = float(vmax) if vmax is not None else 0.0
        except (TypeError, ValueError):
            vmax = 0.0
        out.append((sid, str(s.get("name") or "").upper(), vmax))
    # Strongest first: it is the storm most likely to be looked at, so it is
    # the storm whose products should exist first.
    out.sort(key=lambda r: -r[2])
    return out


def is_invest(sid):
    """90-99 is an invest: an area being watched, not a warned-on cyclone."""
    try:
        return int(sid[2:4]) >= 90
    except (ValueError, IndexError):
        return False


def build_order(storms):
    """The order the storms should be worked in.

    Named systems before invests, each group strongest first. Not just an
    intensity sort: an invest has no official forecast, so half the rows
    cannot speak about it, and a 60-kt invest is worth less attention than a
    30-kt named cyclone that NHC is writing advisories on.

    The tab aims itself at the head of this list, which is the point of having
    one — the storm on screen is then the storm whose products land first.
    """
    named = [s for s in storms if not is_invest(s[0])]
    invests = [s for s in storms if is_invest(s[0])]
    return named + invests


def strongest(storms):
    """The storm the tab should aim itself at, or None."""
    order = build_order(storms)
    return order[0] if order else None


# --------------------------------------------------------------------------
# the plan
# --------------------------------------------------------------------------
def plan(storms, script_for, *, python=None, ai_ok=False,
         rows=None, now=None, ledger=None, root=None, include_fresh=False):
    """Every job worth running right now, most valuable first.

    `storms`     what the feeds returned (any of the shapes normalize_storms
                 accepts), or an already-normalized list of tuples.
    `script_for` name -> absolute script path or None. This is the GUI's
                 SCRIPT_FILES lookup, passed in so this module needs nothing
                 from the GUI.
    `ai_ok`      whether an AI engine is actually configured. False drops the
                 discussion row rather than queueing runs that would fail.
    `rows`       restrict to these row names; default is everything covered.
    `include_fresh` skip the due() filter and return the full rota — what the
                 'build everything now' button wants.
    """
    now = time.time() if now is None else now
    python = python or sys.executable
    rows = set(rows) if rows is not None else set(STORM_ROWS) | set(BASIN_ROWS)
    if storms and isinstance(storms[0], dict):
        storms = normalize_storms(storms)
    storms = list(storms or ())

    jobs = []

    def _add(key, label, row, script_key, args, globs, refresh_s, priority):
        if row not in rows:
            return
        script = script_for(script_key)
        if not (script and os.path.exists(script)):
            log.debug("auto-build: no script for %s (%s)", key, script_key)
            return
        jobs.append(Job(key, label, row, [python, script] + list(args),
                        globs, refresh_s, priority))

    # --- per storm, strongest first ------------------------------------
    for rank, (sid, name, _vmax) in enumerate(build_order(storms)):
        basin = sid[:2].upper()
        slug = _BASIN_SLUG.get(basin, "wpac" if basin in ("SH", "IO") else "atl")
        pretty = f"{name} ({sid})" if name else sid
        # Rank widens the priority band so every row of the storm you are
        # most likely to be looking at is queued ahead of the next storm's.
        band = rank * 10

        _add(f"track:{sid}", f"Storm tracker · {pretty}", "track",
             {"atl": "trop_atl", "epac": "trop_epac",
              "wpac": "trop_wpac"}[slug],
             [f"spaghetti_{slug}", sid, "false"],
             track_globs(slug, sid),
             REFRESH_TRACK_S, band + 1)

        _add(f"diag:{sid}", f"Shear trend · {pretty}", "diag",
             "tc_diag", ["shear", sid],
             [os.path.join("tc_diagnostics", "*", f"tc_shear_{sid}.png")],
             REFRESH_DIAG_S, band + 2)

        # Invests get no discussion: there is no official forecast to reason
        # about, which is the whole substance of the product.
        if ai_ok and not is_invest(sid):
            _add(f"discussion:{sid}", f"AI discussion · {pretty}", "discussion",
                 "tc_discussion", [sid],
                 [os.path.join("tc_discussion", "*", f"{sid}_discussion_*.png")],
                 REFRESH_DISCUSSION_S, band + 4)

        # Recon is NHC-only — the HDOB feed does not cover the JTWC basins.
        # Its freshness is carried by the ledger rather than a glob: the
        # common case is a storm no aircraft has flown, where the run
        # correctly writes nothing, and a file-only rule would re-fly it
        # every launch forever.
        if basin in ("AL", "EP", "CP"):
            _add(f"recon:{sid}", f"Aircraft recon · {pretty}", "recon",
                 "tc_recon",
                 ["plot", "--basin", "atl" if basin == "AL" else "epac",
                  "--product", "both", "--storm", sid],
                 [], REFRESH_DIAG_S, band + 5)

    # --- per basin ------------------------------------------------------
    # The basins that always get one, plus any basin with something alive in
    # it, so a South Indian Ocean cyclone still brings its own environment.
    live = {s[0][:2].upper() for s in storms}
    basins = list(STANDING_BASINS) + [b for b in sorted(live)
                                      if b not in STANDING_BASINS]
    base = (len(storms) + 1) * 10
    year = datetime.now(timezone.utc).year
    seen_slugs = set()
    for i, basin in enumerate(basins):
        slug = _BASIN_SLUG.get(basin)
        pretty = {"AL": "Atlantic", "EP": "E. Pacific", "CP": "C. Pacific",
                  "WP": "W. Pacific", "IO": "N. Indian",
                  "SH": "S. Hemisphere"}.get(basin, basin)
        band = base + i * 10
        # ACE reads the best track, so it can speak for every basin including
        # the ones with no map product of their own.
        _add(f"ace:{basin}", f"Season ACE · {pretty}", "ace",
             "tc_ace", ["season", basin],
             [os.path.join("tc_ace", "*", f"tc_ace_season_{basin}{year}.png")],
             REFRESH_SLOW_S, band + 5)
        if slug is None:
            continue           # IO/SH have no outlook, shear or SST product
        if slug in seen_slugs:
            # CP is NHC's Central Pacific and shares E. Pacific's scripts, so
            # outlook:CP would run the identical command as outlook:EP and
            # write the identical file. ACE above is genuinely per-basin and
            # is emitted for both; these four are not.
            continue
        seen_slugs.add(slug)
        _add(f"outlook:{basin}", f"Genesis outlook · {pretty}", "outlook",
             {"atl": "trop_outlook", "epac": "trop_outlook_epac",
              "wpac": "trop_outlook_wpac"}[slug],
             [os.path.join(_product_out(f"tropical_outlook_{slug}", root),
                           f"{slug}_tropical_outlook.png")],
             [os.path.join(f"tropical_outlook_{slug}", "*",
                           f"{slug}_tropical_outlook*.png")],
             REFRESH_BASIN_S, band + 1)
        _add(f"shear:{basin}", f"Shear map · {pretty}", "shear",
             {"atl": "atl_shear", "epac": "epac_shear",
              "wpac": "wpac_shear"}[slug],
             [os.path.join(_product_out(f"tropical_shear_{slug}", root),
                           f"{slug}_shear_map.png")],
             [os.path.join(f"tropical_shear_{slug}", "*",
                           f"{slug}_shear_map*.png")],
             REFRESH_BASIN_S, band + 2)
        _add(f"sst:{basin}", f"SST + currents · {pretty}", "sst",
             f"{slug}_sst_currents",
             [os.path.join(_product_out(f"{slug}_sst_currents", root),
                           f"{slug}_sst_currents.png")],
             [os.path.join(f"{slug}_sst_currents", "*", "*.png")],
             REFRESH_SLOW_S, band + 3)
        _add(f"waves:{basin}", f"Wave height · {pretty}", "waves",
             "gfswave_maps",
             ["htsgw", os.path.join(_product_out("gfswave_maps", root),
                                    f"gfswave_htsgw_{slug}.png"),
              "--region", {"atl": "atlantic", "epac": "epac",
                           "wpac": "wpac"}[slug], "--fhr", "0"],
             [os.path.join("gfswave_maps", "*", f"gfswave_htsgw_{slug}*.png")],
             REFRESH_BASIN_S, band + 4)

    if not include_fresh:
        jobs = [j for j in jobs if due(j, now, ledger, root)]
    jobs.sort(key=lambda j: (j.priority, -age_of(j, now, root)))
    return jobs


def _product_out(product, root=None):
    """The dated output folder a GUI-computed --out path would point at.

    Computed, NOT created — see Job.prepare(). fb_paths.output_dir() would
    have made the folder as a side effect of being asked where it is, which
    is the wrong thing to do from a function that runs on every heartbeat.

    The auto-build deliberately writes to the REAL output tree, never the
    preview scratch: these renders are unattended, nobody is going to press
    Keep on them, and the scratch is swept on a timer. Writing them where the
    saved products live is also what makes the freshness check survive a
    restart — which is the whole reason this runs at all.
    """
    return os.path.join(root or output_root(), str(product),
                        datetime.now().strftime("%Y%m%d"))


def summarize(jobs):
    """One line for the status label: how much is left, and of what."""
    if not jobs:
        return ""
    rows = {}
    for j in jobs:
        rows[j.row] = rows.get(j.row, 0) + 1
    parts = [f"{n} {r}" for r, n in sorted(rows.items(), key=lambda kv: -kv[1])]
    return f"{len(jobs)} to build — " + ", ".join(parts)


# --------------------------------------------------------------------------
# crediting a run made BY HAND
# --------------------------------------------------------------------------
# The auto-build must not rebuild what Evan just built himself. The output
# tree catches most of that on its own, but not all of it: an Interactive run
# renders live figures rather than writing the product's usual file, and a
# recon plot for a storm nobody flew writes nothing at all. Both look exactly
# like "never built" to a freshness glob.
#
# So the GUI credits the run directly, at the one point every launch passes
# through, and this is the function that decides which key a given command
# pays for. Returning None means "not something the auto-build covers" —
# which is the answer for the overwhelming majority of commands the app runs.
# Each row's refresh window, reachable from a bare key. The planner already
# hands every Job its own refresh_s; this is for the paths that hold a key
# WITHOUT having built a Job for it — crediting a hand-made product, and
# saying out loud how long it is now crossed off for.
ROW_REFRESH = {"track": REFRESH_TRACK_S, "diag": REFRESH_DIAG_S,
               "recon": REFRESH_DIAG_S, "discussion": REFRESH_DISCUSSION_S,
               "outlook": REFRESH_BASIN_S, "shear": REFRESH_BASIN_S,
               "waves": REFRESH_BASIN_S, "sst": REFRESH_SLOW_S,
               "ace": REFRESH_SLOW_S}

_SLUG_BASIN = {"atl": "AL", "epac": "EP", "wpac": "WP"}
_REGION_BASIN = {"atlantic": "AL", "epac": "EP", "wpac": "WP"}


def key_for_command(argv):
    """The auto-build key a manual run of `argv` satisfies, or None.

    Deliberately strict about the product, not just the row. Generating the
    Dvorak trend for a storm does not make its shear trend current, and a
    Marine Key Messages run is not a spaghetti plot — crediting either would
    cross a product off the list that nobody actually built.
    """
    argv = [str(a) for a in (argv or ())]
    if len(argv) < 2:
        return None
    script = os.path.basename(argv[1]).lower()
    if not script.endswith(".py"):
        return None
    stem, args = script[:-3], argv[2:]

    def _flag(name):
        return args[args.index(name) + 1] if name in args[:-1] else None

    def _sid(raw):
        sid = (raw or "").strip().upper()
        return sid if re.fullmatch(r"[A-Z]{2}\d{6}", sid) else None

    # --- per storm -----------------------------------------------------
    if stem in ("tropical_atl", "tropical_epac", "tropical_wpac"):
        # Only the spaghetti subcommand; marine_key_messages_* is the other
        # product on the same row and proves nothing about this one.
        if args and args[0].startswith("spaghetti_"):
            sid = _sid(args[0:2][-1] if len(args) > 1 else "")
            return f"track:{sid}" if sid else None
        return None
    if stem == "tc_diagnostics":
        if args and args[0] == "shear" and len(args) > 1:
            sid = _sid(args[1])
            return f"diag:{sid}" if sid else None
        return None
    if stem == "tc_discussion":
        sid = _sid(args[0]) if args else None
        return f"discussion:{sid}" if sid else None
    if stem == "tc_recon":
        if args and args[0] == "plot":
            sid = _sid(_flag("--storm"))
            # A basin-wide recon run (no --storm) covers no single storm's
            # key, and a run pinned to one --mission is not the "newest
            # mission" plot the schedule builds.
            if sid and _flag("--mission") is None:
                return f"recon:{sid}"
        return None

    # --- per basin -----------------------------------------------------
    if stem == "tc_ace":
        if len(args) > 1 and args[0] == "season":
            basin = args[1].strip().upper()
            return f"ace:{basin}" if re.fullmatch(r"[A-Z]{2}", basin) else None
        return None
    for prefix, row in (("tropical_outlook_", "outlook"),
                        ("tropical_shear_", "shear")):
        if stem.startswith(prefix):
            basin = _SLUG_BASIN.get(stem[len(prefix):])
            return f"{row}:{basin}" if basin else None
    if stem.endswith("_sst_currents"):
        basin = _SLUG_BASIN.get(stem[:-len("_sst_currents")])
        return f"sst:{basin}" if basin else None
    if stem == "gfswave_maps":
        # Only significant wave height, and only when the region matches a
        # basin the schedule covers. Swell trains and point forecasts are
        # different products.
        if args and args[0] == "htsgw":
            basin = _REGION_BASIN.get((_flag("--region") or "").lower())
            return f"waves:{basin}" if basin else None
        return None
    return None


def hold_for(key, ok=True):
    """How long a key stays crossed off after a run: the product's own
    refresh window when it worked, the short fail leash when it did not."""
    if not ok:
        return RETRY_FAIL_S
    return ROW_REFRESH.get(str(key).split(":", 1)[0], REFRESH_BASIN_S)


def describe_hold(seconds):
    """'3 hours', '45 minutes' — for saying what just happened in words."""
    if seconds >= 7200:
        h = seconds / 3600.0
        return f"{h:.0f} hours" if abs(h - round(h)) < 0.05 else f"{h:.1f} hours"
    if seconds >= 3600:
        return "1 hour"
    return f"{round(seconds / 60)} minutes"
