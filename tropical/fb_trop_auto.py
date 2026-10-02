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
both — gets its tracker, its shear/intensity diagnostics and, in the NHC basins,
its recon plot. (Not its AI discussion, since 2026-09-25: see ON_REQUEST_ROWS.) Every basin gets its genesis outlook,
its shear map, its SST and wave field, and (since 2026-09-18) the rest of its
environment: the three SST-anomaly charts, ocean heat potential, mid-level dry
air, Saharan dust and the deep-layer steering flow. That is the whole Tropical
tab bar two rows: the meso models (a GRIB download per storm per cycle, too
heavy to run unasked) and bathymetry (there is no default location to render).

WHY A LEDGER AND NOT JUST MTIMES. Freshness is read off the output tree
first, because that is the truth and it survives a restart for free: a cone
rendered twenty minutes ago is a cone, whoever made it — the watch scripts,
a hand click, or the last run of this. But an mtime alone cannot answer for
a product that legitimately renders NOTHING. Aircraft Recon on a storm no
plane has flown writes no file (and exits EXIT_NOTHING, a finished run -- see
outcome); a tracker for a storm with nothing posted yet writes none and exits
0. On an mtime-only rule those retry on every launch
forever — which, in a dev tree that gets relaunched twenty times an hour, is
a permanent background load and (for the discussion row) a permanent bill.
So every ATTEMPT is recorded too, and a key that was tried recently is not
tried again, file or no file.

AND WHY NOT JUST MTIMES EITHER. An mtime answers "when was this rendered",
never "what is in it", and the difference is not academic. Hurricane Lowell
spent four days quoting advisory 11 — a bulletin NHC had replaced eighteen
times — while this planner rebuilt its tracker on schedule every three hours
and the tab reported "all current" at every tick. Every word of that was true
about the FILE. So the cone now leaves a stamp naming the advisory it actually
drew (tropical_*.write_advisory_stamp), and a stamp behind the advisory the
office currently has out retires the product however new it is. The tracker and
the AI discussion both answer to this — they are the two rows that quote the
bulletin rather than the data underneath it. The shear, recon and basin rows do
not: they read the best track, the model fields and the HDOB feed, none of which
an advisory roll invalidates.

The discussion row is the one that costs money per run, so its arithmetic is
worth stating. Its own clock is twelve hours (two runs a day per storm); tied to
the advisory it follows the full six-hourly cycle instead, so four a day per
storm at the busiest, and fewer whenever the offices are not issuing. Majors are
compared, so the intermediate advisories do not double that again.

Nothing here imports Qt or touches a widget: it is a pure function of the
storm list, the clock and the output tree, which is what makes it testable.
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
#   RECON        The odd one out, and the reason it has a constant of its own.
#                Every other row reads something that is REISSUED -- an
#                advisory, a model cycle, a daily analysis -- so a window
#                measured in hours only ever costs you the tail of one cycle.
#                HDOB is not reissued: the aircraft transmits a fresh 10-minute
#                set the whole time it is on station, and each one is a new
#                file that extends the SAME mission. On the diagnostic's
#                six-hour window that meant the plot on screen could sit most
#                of a sortie behind the feed -- built off HDOB 16 while the
#                crew was transmitting HDOB 42, missing every eyewall pass in
#                between, which is precisely the part you opened it for. Twenty
#                minutes is two transmissions' slack on a run that costs ~5 s
#                (the per-file cache makes a re-scan nearly all local reads).
REFRESH_TRACK_S = 3 * 3600
REFRESH_DIAG_S = 6 * 3600
REFRESH_BASIN_S = 6 * 3600
REFRESH_SLOW_S = 12 * 3600
REFRESH_DISCUSSION_S = 12 * 3600
REFRESH_RECON_S = 20 * 60
# FrostByte's own microwave passes (engine/mw_raw.py). The three ATMS birds
# cross a storm every few hours between them; an hourly look catches each new
# pass within the hour, and a look with nothing new costs a listing and ~10 s
# (every pass already drawn is served from disk).
REFRESH_MICROWAVE_S = 60 * 60
# Built ahead: the products the Satellite page's FrostByte Microwave bird opens
# on. The rest render when they are picked.
MICROWAVE_PRODUCTS = "89,165,37,89pct,color37,ascat"

# ...but only while there is a mission to follow. The common case by far is a
# storm no aircraft has flown, where the run correctly writes nothing, and
# re-asking the HDOB archive every twenty minutes for every such storm is all
# cost and no product. A run that finished with nothing to make is therefore
# held for this window instead -- the old six-hour leash, which is the right
# clock for "has anyone been tasked yet".
REFRESH_RECON_NOTHING_S = 6 * 3600

# An invest with no track posted anywhere yet (the shear trend and forecast;
# see tc_diagnostics.EXIT_NOTHING). The first best track or tracker run can
# land at any hour, and the look is cheap -- a b-deck and an a-deck -- so it
# is asked hourly rather than on the six-hour diagnostic window, which would
# leave a new invest's charts up to six hours behind its first track.
REFRESH_NO_TRACK_S = 60 * 60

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
STORM_ROWS = ("track", "diag", "shearfcst", "recon", "microwave")
# Rows plan() still knows how to schedule but only builds when a caller names
# them in `rows`. The AI discussion left the default on 2026-09-25: every
# discussion loads the local llama-server (~15-18 GB, most of it invisible in
# System Monitor), and a queue of them spread between the other storm products
# kept it resident, so the "idle" app sat near 30 GB. Evan: stop auto-building
# them. The Storms tab's own Discussion button is untouched.
ON_REQUEST_ROWS = ("discussion",)
ALL_ROWS = STORM_ROWS + ON_REQUEST_ROWS
BASIN_ROWS = ("outlook", "shear", "sst", "waves", "ace",
              # The environment set added 2026-09-18. Three of them ride the
              # daily ocean analyses (SLOW); dry air, dust and steering ride
              # the model cycle like the shear map does.
              "sstanom", "sstachg", "sstarel", "ohc",
              "dryair", "dust", "steering")

# The exit code a product uses for "the run worked and there is nothing to
# make" (tc_recon.EXIT_NO_FLIGHTS: no aircraft has flown the storm). Only the
# rows listed here speak it -- elsewhere a non-zero exit is a failure, and
# tc_discussion's 3-5 are real ones -- with what the tab says instead of
# "failed".
EXIT_NOTHING = 10
NOTHING_SAID = {"recon": "no aircraft has flown it",
                "microwave": "no ATMS pass has seen it yet",
                # tc_diagnostics.NOTHING_SAID / tc_shear_fcst.NOTHING_SAID
                "diag": "no best track posted for it yet",
                "shearfcst": "no forecast track for it yet"}


def outcome(key, code):
    """'built', 'nothing' (a finished run with nothing to make) or 'failed'
    for a run of `key` that exited `code`. Both of the first two are a
    success to the ledger: a storm no plane has flown is held for the row's
    own refresh window, not the fail leash."""
    if code == 0:
        return "built"
    if code == EXIT_NOTHING and str(key).split(":", 1)[0] in NOTHING_SAID:
        return "nothing"
    return "failed"


class Job:
    """One thing to build: what to run, and what proves it is already done."""

    __slots__ = ("key", "label", "row", "argv", "globs", "refresh_s",
                 "priority", "sid", "stamp_globs", "nothing_refresh_s")

    def __init__(self, key, label, row, argv, globs, refresh_s, priority,
                 sid=None, stamp_globs=None, nothing_refresh_s=None):
        self.key = key
        self.label = label
        self.row = row
        self.argv = list(argv)
        self.globs = list(globs)
        # Which storm this job speaks for, and where that storm's products leave
        # their advisory stamp. Both None for the basin rows, which answer to a
        # synoptic cycle rather than to any one storm's advisory.
        self.sid = sid
        self.stamp_globs = list(stamp_globs or ())
        self.refresh_s = refresh_s
        # How long a run that FINISHED WITH NOTHING TO MAKE holds the key.
        # Defaults to the row's own window, which is the answer for every row
        # that cannot report that outcome at all; recon overrides it, because
        # "no aircraft has flown it" moves on a completely different clock
        # from "the aircraft on station has transmitted again".
        self.nothing_refresh_s = (refresh_s if nothing_refresh_s is None
                                  else nothing_refresh_s)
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

    def record(self, key, ok, now=None, nothing=False):
        """Book an attempt. `nothing` marks the third outcome -- a run that
        finished cleanly with nothing to make -- which is a success to `ok`
        but answers to its own refresh window (see Job.nothing_refresh_s).
        The flag is only written when true, so an older ledger and a row that
        never reports the outcome both read back as the plain success they
        are."""
        ent = {"t": float(now if now is not None else time.time()),
               "ok": bool(ok)}
        if nothing:
            ent["nothing"] = True
        self.entries[key] = ent
        return self.save()

    def held_until(self, job, now, superseded=False):
        """When `job` may next be attempted, from the attempt record alone.

        A successful attempt holds the key for the product's own refresh
        window; a failed one for the shorter fail leash; one that finished
        with nothing to make for the job's `nothing_refresh_s`, which is the
        same window for every row but recon. Returns 0.0 for a key that has
        never been tried.

        `superseded` says the product on disk quotes a replaced advisory. A run
        that "succeeded" into a stale cone has not really succeeded, so it may not
        claim the full refresh window — but it still holds the fail leash, which is
        what keeps a product that cannot reach the new advisory (a feed outage, a
        bulletin NHC has not posted yet) retrying hourly instead of continuously.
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
        if not ent.get("ok"):
            hold = RETRY_FAIL_S
        elif ent.get("nothing"):
            hold = getattr(job, "nothing_refresh_s", job.refresh_s)
        else:
            hold = job.refresh_s
        if superseded:
            hold = min(hold, RETRY_FAIL_S)
        return when + hold

    def failed_since(self, key, when):
        """Is the newest attempt at `key` a failure booked at or after
        `when` (an mtime)? A run is booked failed at launch and again when
        it fails or is killed, so a file with an mtime at or before that
        booking came from the attempt that failed."""
        ent = self.entries.get(key)
        if not isinstance(ent, dict) or ent.get("ok"):
            return False
        try:
            return float(ent.get("t") or 0.0) >= float(when)
        except (TypeError, ValueError):
            return False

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
    return [g for pat in fam for g in under(f"tropical_{slug}", pat)]


# The output tree is NOT uniform. The basin scripts write into
# tropical_<slug>/<YYYYMMDD>/, tc_discussion writes flat into tc_discussion/, and a glob
# that assumes the wrong one matches nothing at all -- which is not a theoretical cost:
# the discussion row's freshness glob asked for tc_discussion/*/<sid>_discussion_*.png
# against a flat folder, matched zero files forever, and so ran with its file brake
# silently disabled. A PAID product was held only by the attempt ledger, meaning a cleared
# or corrupt ledger re-ran every live storm's discussion with nothing on disk to say it
# already existed. Ask for every layout instead of guessing one.
_LAYOUTS = ("", "*", os.path.join("*", "*"))


def under(subdir, pattern):
    """`pattern` under `subdir`, flat or one or two dated levels down."""
    return [os.path.join(subdir, d, pattern) for d in _LAYOUTS]


# Which advisory a finished product was built from, written beside it by the renderer and
# read back here. The format lives in this module because this is what consumes it; the
# producers (tropical_atl/epac's cone, tc_discussion's card) call write_advisory_stamp.
ADVISORY_STAMP_SUFFIX = "_built_advisory.json"


def stamp_globs(subdir, sid):
    """Where a product under `subdir` leaves its advisory stamp."""
    return under(subdir, f"{sid}{ADVISORY_STAMP_SUFFIX}")


def write_advisory_stamp(output_dir, storm_id, adv_nr, office=None, adv_time=None,
                         consensus=False):
    """Record the advisory a product was built from, beside the product.

    `consensus` says the cone is FrostByte's consensus stand-in: the advisory was out but
    its official forecast track was not to be had. superseded() treats that as stale.

    Returns the path written, or None. NEVER raises: the picture is saved and announced
    before this runs, and a rota that finds no stamp simply falls back to the mtime rule
    it used before stamps existed. One file per storm per folder, overwritten each run --
    the only question ever asked of it is "what does the newest one say".
    """
    try:
        if not (output_dir and storm_id and adv_nr):
            return None
        path = os.path.join(output_dir,
                            f"{str(storm_id).upper()}{ADVISORY_STAMP_SUFFIX}")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"sid": str(storm_id).upper(),
                       "advisory": str(adv_nr),
                       "office": office or "",
                       "advisory_time": (adv_time.isoformat()
                                         if adv_time is not None else ""),
                       "consensus": bool(consensus),
                       "built": datetime.now(timezone.utc).isoformat()},
                      fh, indent=1, sort_keys=True)
        return path
    except (OSError, TypeError, ValueError, AttributeError) as e:
        log.debug("advisory stamp not written (%s: %s)", type(e).__name__, e)
        return None


def adv_major(x):
    """The advisory NUMBER as an int, ignoring an intermediate letter and any padding.

    '029' -> 29, '11A' -> 11, '' -> None. Majors are compared because an INTERMEDIATE
    advisory (5A) republishes the position and watches but not the forecast track -- the
    cone is still the last full advisory's, so 5A must not read as newer than 5 and send
    the tracker round again every three hours for nothing.
    """
    m = re.match(r"\s*0*(\d+)", str(x or ""))
    return int(m.group(1)) if m else None


def advisory_numbers(storms):
    """{SID: advisory number} from whatever the feeds returned.

    fb_storm_globe.active_systems spells it 'adv',
    tc_discussion.list_active_storms_worldwide spells it 'advisory', and the JTWC-basin
    entries in both carry neither -- those simply stay out of the mapping, which is what
    leaves the West Pacific on the plain mtime rule (JTWC numbers warnings, not advisories,
    and nothing downstream stamps one).
    """
    out = {}
    for s in storms or ():
        if not isinstance(s, dict):
            continue
        m = re.match(r"^([A-Za-z]{2})(\d{2})(\d{4})", str(s.get("id") or "").strip())
        if not m:
            continue
        nr = adv_major(s.get("adv", s.get("advisory")))
        if nr is not None:
            out["".join(m.groups()).upper()] = nr
    return out


def built_advisory(job, root=None):
    """The advisory number this job's newest output was built from, or None.

    None means "no stamp to read" -- a product rendered before stamps existed, a basin
    row, or a JTWC storm -- and every caller treats that as "cannot tell", falling back to
    the mtime rule rather than guessing the product is stale.
    """
    stamp = built_stamp(job, root)
    return stamp[0] if stamp else None


def built_stamp(job, root=None):
    """(advisory number, consensus) off this job's newest stamp, or None."""
    if not job.stamp_globs:
        return None
    root = root or output_root()
    best_t, best = 0.0, None
    for pat in job.stamp_globs:
        for path in glob.iglob(os.path.join(root, pat)):
            try:
                mt = os.path.getmtime(path)
                if mt <= best_t:
                    continue
                with open(path, "r", encoding="utf-8") as fh:
                    data = json.load(fh) or {}
                nr = adv_major(data.get("advisory"))
                consensus = bool(data.get("consensus"))
            except (OSError, ValueError, TypeError, AttributeError):
                continue
            if nr is not None:
                best_t, best = mt, (nr, consensus)
    return best


def superseded(job, advisories, root=None):
    """Is this job's newest product built from an advisory that has since been replaced?

    THE POINT. Freshness by mtime cannot see content, and that is not a hypothetical gap:
    Lowell (EP122026) spent four days quoting advisory 11 while the tracker was rebuilt on
    schedule every three hours and the panel said "all current" at every tick -- true about
    the file, blind to what was in it. A stamp naming the advisory the cone actually drew
    turns that into something answerable: NHC has 29 out, this product says 11, rebuild it
    whatever its mtime says.

    Conservative in both directions. No stamp, no storm, or no advisory in the feed and the
    answer is False -- the old rule stands rather than a guess sending everything round
    again on first launch.

    A stamp marked `consensus` is stale whatever its number: that cone is FrostByte's
    stand-in, drawn because the advisory's official forecast was not to be had yet, and
    stamped with the same advisory number the official cone will carry -- so the number
    alone held the stand-in up for the full refresh window after the official cone posted.
    It rides the fail leash instead until an official cone is drawn.
    """
    if not (job.sid and job.stamp_globs and advisories):
        return False
    current = advisories.get(job.sid)
    if current is None:
        return False
    stamp = built_stamp(job, root)
    if stamp is None:
        return False
    built, consensus = stamp
    return consensus or built < current


def mw_render_glob(sid):
    """Where mw_raw.py files a storm's 89 GHz passes -- ABSOLUTE, since they
    live in the cache rather than the output tree (os.path.join leaves an
    absolute pattern alone, so newest_match takes it as it is)."""
    base = (fb_paths.CACHE_DIR if fb_paths is not None
            else os.path.join(os.path.expanduser("~"), ".cache", "frostbyte"))
    return os.path.join(base, "mw_raw", "renders", str(sid).lower(),
                        "minimal", "89", "*.png")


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


def due(job, now, ledger=None, root=None, advisories=None):
    """Should `job` run right now?

    Two independent brakes, and either one holds it: a fresh enough file on
    disk, or a recent attempt. The file is checked first because it is the
    stronger claim — it does not matter who rendered the cone, only that a
    current one exists.

    Unless the cone that exists is quoting a bulletin NHC has already replaced.
    `superseded` reads the advisory stamp the product left beside itself, and when
    that advisory is behind the one the feed reports, RELEASES the file brake: a
    current-looking file is exactly what a frozen product looks like. The attempt
    brake is not released, only shortened to the fail leash — so a product that
    genuinely cannot reach the new advisory retries on the 45-minute cadence a
    failure gets, instead of spinning.

    Nor does a file the last attempt left behind when that attempt FAILED. A
    tracker suite saves its model-track PNG ten minutes into a fourteen-minute
    run and its cone, intensity and landfall charts last; killed in between
    (the app closed, the switch turned off) or dying there, it leaves a fresh
    track_guidance PNG that matched the globs and held the job for the full
    three hours with no cone on the tab. So when the ledger's newest entry
    for the key is a failure booked at or after the newest matching file, the
    file proves nothing and the fail leash decides. A file newer than the
    failure -- the watch script's, a hand run's -- still holds it.
    """
    stale_adv = superseded(job, advisories, root)
    newest = newest_match(job.globs, root)
    if (not stale_adv and newest > now - job.refresh_s
            and not (ledger is not None
                     and ledger.failed_since(job.key, newest))):
        return False
    if ledger is not None and ledger.held_until(job, now, superseded=stale_adv) > now:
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
         rows=None, now=None, ledger=None, root=None, include_fresh=False,
         advisories=None):
    """Every job worth running right now, most valuable first.

    `storms`     what the feeds returned (any of the shapes normalize_storms
                 accepts), or an already-normalized list of tuples.
    `script_for` name -> absolute script path or None. This is the GUI's
                 SCRIPT_FILES lookup, passed in so this module needs nothing
                 from the GUI.
    `ai_ok`      whether an AI engine is actually configured. False drops the
                 discussion row rather than queueing runs that would fail.
    `rows`       restrict to these row names; default is STORM_ROWS plus
                 BASIN_ROWS -- everything but ON_REQUEST_ROWS (the discussion).
    `include_fresh` skip the due() filter and return the full rota — what the
                 'build everything now' button wants.
    `advisories` {SID: advisory number} the offices currently have out, from
                 advisory_numbers(). Lets due() retire a tracker whose own stamp
                 says it drew an older bulletin, however new its file is. Omitted
                 (or empty) leaves every job on the plain mtime rule.
    """
    now = time.time() if now is None else now
    python = python or sys.executable
    rows = set(rows) if rows is not None else set(STORM_ROWS) | set(BASIN_ROWS)
    if storms and isinstance(storms[0], dict):
        # The advisory numbers live on the raw feed dicts, which normalize_storms
        # throws away — so read them here, before that happens, unless the caller
        # already did it (the GUI keeps normalized tuples between ticks).
        if advisories is None:
            advisories = advisory_numbers(storms)
        storms = normalize_storms(storms)
    storms = list(storms or ())

    jobs = []

    def _add(key, label, row, script_key, args, globs, refresh_s, priority,
             sid=None, stamps=None, nothing_refresh_s=None):
        if row not in rows:
            return
        script = script_for(script_key)
        if not (script and os.path.exists(script)):
            log.debug("auto-build: no script for %s (%s)", key, script_key)
            return
        jobs.append(Job(key, label, row, [python, script] + list(args),
                        globs, refresh_s, priority, sid=sid, stamp_globs=stamps,
                        nothing_refresh_s=nothing_refresh_s))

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
             REFRESH_TRACK_S, band + 1,
             # The tracker is the row that QUOTES the advisory — its cone, title and
             # valid time are the bulletin. The other rows read the best track, the
             # model fields or the HDOB feed, none of which an advisory roll
             # invalidates, and the discussion row is billed per run and stays on its
             # deliberate twice-a-day clock.
             sid=sid, stamps=stamp_globs(f"tropical_{slug}", sid))

        _add(f"diag:{sid}", f"Shear trend · {pretty}", "diag",
             "tc_diag", ["shear", sid],
             [os.path.join("tc_diagnostics", "*", f"tc_shear_{sid}.png")],
             REFRESH_DIAG_S, band + 2, nothing_refresh_s=REFRESH_NO_TRACK_S)

        # Its forward half (2026-09-24): SHIPS + GFS + ECMWF IFS/AIFS shear
        # along the official track. Rides the model cycle like the trend.
        _add(f"shearfcst:{sid}", f"Shear forecast · {pretty}", "shearfcst",
             "tc_diag", ["shearfcst", sid],
             [os.path.join("tc_diagnostics", "*", f"tc_shearfcst_{sid}.png")],
             REFRESH_DIAG_S, band + 2, nothing_refresh_s=REFRESH_NO_TRACK_S)

        # Invests get no discussion: there is no official forecast to reason
        # about, which is the whole substance of the product.
        if ai_ok and not is_invest(sid):
            _add(f"discussion:{sid}", f"AI discussion · {pretty}", "discussion",
                 "tc_discussion", [sid],
                 under("tc_discussion", f"{sid}_discussion_*.png"),
                 REFRESH_DISCUSSION_S, band + 4,
                 # The discussion reasons ABOUT the advisory -- its current-conditions
                 # block, its intensity argument and its forecast reasoning are all that
                 # bulletin -- so one written from a superseded advisory describes a storm
                 # that no longer exists, and no mtime can tell you that. This is the one
                 # row that costs money per run, so the shortened leash matters here more
                 # than anywhere: it is the fail leash, not a free-running loop.
                 sid=sid, stamps=stamp_globs("tc_discussion", sid))

        # FrostByte's own microwave passes, drawn from ATMS brightness temps.
        # They land in the cache, where the Satellite page's pass gallery
        # reads them -- so its freshness glob points there, not at the output
        # tree. The minimal look: these are read inside the app.
        _add(f"microwave:{sid}", f"Microwave passes · {pretty}", "microwave",
             "mw_raw",
             ["build", "--storm", sid, "--product", MICROWAVE_PRODUCTS,
              "--look", "minimal", "--nice", "10"],
             [mw_render_glob(sid)], REFRESH_MICROWAVE_S, band + 3)

        # Recon is NHC-only — the HDOB feed does not cover the JTWC basins.
        # Its freshness is carried by the ledger rather than a glob: the
        # common case is a storm no aircraft has flown, where the run
        # correctly writes nothing, and a file-only rule would re-fly it
        # every launch forever.
        #
        # The two windows are the whole point of this row. A flown storm is
        # followed at HDOB speed (REFRESH_RECON_S) so the plot keeps up with
        # the aircraft; an unflown one falls back to the six-hour question
        # "has anyone been tasked yet" (REFRESH_RECON_NOTHING_S) rather than
        # re-reading the archive three times an hour for a storm no plane has
        # ever pointed at.
        if basin in ("AL", "EP", "CP"):
            _add(f"recon:{sid}", f"Aircraft recon · {pretty}", "recon",
                 "tc_recon",
                 ["plot", "--basin", "atl" if basin == "AL" else "epac",
                  "--product", "live", "--storm", sid],
                 [], REFRESH_RECON_S, band + 5,
                 nothing_refresh_s=REFRESH_RECON_NOTHING_S)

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
        # The environment set. All five scripts take --basin and write
        # <slug>_<stem>.png into their own product folder, which is why one
        # loop covers seven rows: the file name IS the contract between this
        # planner, the GUI's handler and the script's own default.
        for row, script, sub, stem, refresh in (
                ("sstanom", "sst_anomaly", "anom", "sst_anomaly", REFRESH_SLOW_S),
                ("sstachg", "sst_anomaly", "change", "ssta_7day_change", REFRESH_SLOW_S),
                ("sstarel", "sst_anomaly", "relative", "ssta_vs_global", REFRESH_SLOW_S),
                ("ohc", "ocean_heat", None, "ocean_heat", REFRESH_SLOW_S),
                ("dryair", "tropical_env", "dryair", "dry_air", REFRESH_BASIN_S),
                ("dust", "tropical_env", "dust", "saharan_dust", REFRESH_BASIN_S),
                ("steering", "tropical_env", "steering", "steering_flow",
                 REFRESH_BASIN_S)):
            out = os.path.join(_product_out(script, root), f"{slug}_{stem}.png")
            args = ([sub] if sub else []) + [out, "--basin", slug]
            _add(f"{row}:{basin}",
                 f"{_ENV_TITLES[row]} · {pretty}", row, script, args,
                 [os.path.join(script, "*", f"{slug}_{stem}*.png")],
                 refresh, band + _ENV_BAND[row])

        _add(f"waves:{basin}", f"Wave height · {pretty}", "waves",
             "gfswave_maps",
             ["htsgw", os.path.join(_product_out("gfswave_maps", root),
                                    f"gfswave_htsgw_{slug}.png"),
              "--region", {"atl": "atlantic", "epac": "epac",
                           "wpac": "wpac"}[slug], "--fhr", "0"],
             [os.path.join("gfswave_maps", "*", f"gfswave_htsgw_{slug}*.png")],
             REFRESH_BASIN_S, band + 4)

    if not include_fresh:
        jobs = [j for j in jobs if due(j, now, ledger, root, advisories)]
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
               "shearfcst": REFRESH_DIAG_S,
               "microwave": REFRESH_MICROWAVE_S,
               "recon": REFRESH_RECON_S, "discussion": REFRESH_DISCUSSION_S,
               "outlook": REFRESH_BASIN_S, "shear": REFRESH_BASIN_S,
               "waves": REFRESH_BASIN_S, "sst": REFRESH_SLOW_S,
               "ace": REFRESH_SLOW_S,
               # OISST is a once-a-day analysis and ESPC's ocean fields move
               # on the same clock; the three GFS/GEFS charts ride the
               # six-hourly cycle the shear map does.
               "sstanom": REFRESH_SLOW_S, "sstachg": REFRESH_SLOW_S,
               "sstarel": REFRESH_SLOW_S, "ohc": REFRESH_SLOW_S,
               "dryair": REFRESH_BASIN_S, "dust": REFRESH_BASIN_S,
               "steering": REFRESH_BASIN_S}

_SLUG_BASIN = {"atl": "AL", "epac": "EP", "wpac": "WP"}

# What the tab calls each environment row, and where it sits in the basin's
# band. The ocean rows come first: they are the slowest-moving and the ones a
# person opens the tab expecting to already be there.
_ENV_TITLES = {"sstanom": "SST anomaly", "sstachg": "SSTA 7-day change",
               "sstarel": "SSTA vs. global mean", "ohc": "Ocean heat potential",
               "dryair": "Mid-level dry air", "dust": "Saharan dust",
               "steering": "Steering flow"}
_ENV_BAND = {"sstanom": 6, "sstachg": 7, "sstarel": 8, "ohc": 9,
             "dryair": 3.3, "dust": 3.5, "steering": 3.7}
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
        if args and args[0] in ("shear", "shearfcst") and len(args) > 1:
            sid = _sid(args[1])
            row = "diag" if args[0] == "shear" else "shearfcst"
            return f"{row}:{sid}" if sid else None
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
    # The environment set: one script per family, the basin on --basin, and
    # for the two that carry subcommands the product is args[0]. A dry-air
    # run proves nothing about the steering chart, so the subcommand is part
    # of the key and not just the script name.
    if stem in ("sst_anomaly", "tropical_env", "ocean_heat"):
        basin = _SLUG_BASIN.get((_flag("--basin") or "").lower())
        if not basin:
            return None
        if stem == "ocean_heat":
            return f"ohc:{basin}"
        row = {"anom": "sstanom", "change": "sstachg", "relative": "sstarel",
               "dryair": "dryair", "dust": "dust",
               "steering": "steering"}.get(args[0] if args else "")
        return f"{row}:{basin}" if row else None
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
