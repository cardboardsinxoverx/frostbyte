"""The analysis rota's bookkeeping: which analysis chart is built, where it
is, and whether it is still current.

The Charts page (fb_codmodels / gui_web/model_page.html) has two sides. The
Forecast side is fed by the fan rota, which files every hour it renders in
PREVIEW_ROOT/_fans.json. This is the same thing for the Analysis side: the
launcher's analysis lane (frostbyte_gui._ana_*) renders the chart on screen —
and then the rest of the group it sits in — into the preview scratch, and
files each one HERE, so the page shows a chart by looking it up rather than
by starting a run that lands on the Preview tab.

Three rules carried over from the fan rota, because each was learned there:

  the key is DERIVED from the command   a hand-kept tuple beside it forgets a
                                        flag one day and serves a different
                                        chart under the right label
  freshness lives on DISK               relaunching the app does not restart
                                        the queue
  the child says what it made           the ✅ lines, never a guess at a name

No Qt in here, so the tests need no display.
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

# ".pane" since 2026-09-19: the charts filed here are drawn for the page's
# pane (fb_pane, FB_PANE=1 in the lane) -- 0.7 of the plate's inches, so the
# town names can be read at 630 px of height. The 3600 px frames the older
# "_analysis.json" names are a different picture under the same argv, and a
# new file is how they stop answering for it without a word added to any key.
# frostbyte_gui._fan_index_path does the same for the forecast fans.
INDEX_NAME = "_analysis.pane.json"

# How long a built chart answers for its product. The CONUS row reads the
# hourly RAP and the surface obs; every other row reads GFS, whose analysis
# moves with the 6-hourly cycle — asked at half that so a new cycle is on the
# page within three hours of posting, not six.
REFRESH_S = {"conus": 3600}
DEFAULT_REFRESH_S = 3 * 3600

# A chart that failed sits out rather than winning every slot forever.
FAIL_COOLDOWN_S = 20 * 60
FAIL_COOLDOWN_MAX_S = 3 * 3600

# Groups the rota builds only when one of their products is ON SCREEN: the
# 14-day severe suite is a GEFS ensemble run per product, which is an
# afternoon of CPU to walk ahead through unasked.
NO_WALK_GROUPS = ("Severe 14-Day",)

_SAVED = (r'✅.*?Saved:\s*(\S+\.png)', r'✅\s*Generated\s+(\S+\.png)')

# CHARTS WHOSE PICTURE CHANGED UNDER AN UNCHANGED COMMAND LINE.
#
# Both rotas key what they built on the command that built it, which is right
# for as long as the command is the whole recipe. It stops being the whole
# recipe the day an ENGINE changes what a subcommand draws: the argv is the
# same, so the frames rendered before the change answer for the chart after
# it. For the analysis side that is an hour or three of the old picture; for a
# forecast fan it is until the model's next cycle, and for a fan pinned to one
# run (--run in the recipe, kept for ever) it is for good. From the desk that
# is a change that "did nothing".
#
# So a subcommand listed here carries its epoch in BOTH keys (key() below and
# frostbyte_gui.fan_key), and bumping it retires every frame of that chart at
# once: the old records are simply never looked up again and leave with the
# preview sweep. It says nothing about the command and is never passed to an
# engine.
#
#   thickness  2026-09-19  the boxology boxes and the air-mass origin layers on
#                          every region's analysis and at every forecast hour,
#                          and H/L stamps only inside a closed isobar
#              2026-09-19b the terrain guard took the plateau highs off it
#              2026-09-19c the upwind margin is anchored at the seam: no more
#                          trails racing along the frame edge on a chart whose
#                          model and GFS disagree there
#   mslp       2026-09-19  the surface chart's H/L stamps: closed isobar and
#                          terrain guard (fb_pressure_centers)
#   slpprecip, cprecip, ceil, vis
#              2026-09-19  the same two rules on forecast_maps' stamped MSLP
#                          overlay, which all four draw
#   forecast_maps.py:mslp
#              2026-09-19b the CONUS surface FORECAST had no H/L at all, so the
#                          entry above retired its frames for a chart that had
#                          not changed; now it stamps, by the same rule
#   wind300, wind200
#              2026-09-21  the jet cores wear the globe's colors (PFJ
#                          yellow, STJ salmon), the weak-wind fade, and a
#                          blended upper-air title no longer says ICON twice
#              2026-09-21b the STJ floors came down from winter numbers (100
#                          kt core at 300, 110 at 200) to 50 kt membership
#                          and a 60/70 kt max, so an autumn STJ is marked
#              2026-09-21c a jet max is RELATIVE: 10 kt above its col on the
#                          membership floor, no core floor (shoulder bumps
#                          lose their stars, bare 60-75 kt maxima gain them);
#                          no dateline double stars; the PFJ/STJ ordering
#                          veto stays in its own hemisphere
#              2026-09-27  the classes read the dynamic tropopause (GFS 2 PVU
#                          theta >= 337.5 K is the STJ; the 40-deg cap only in
#                          a hemisphere's summer), superposition is one
#                          tropopause wall, and an axis no longer flips class
#                          for under 2.5 deg -- the ridge-crest STJ at 46N
#                          was PFJ, and a Labrador core was magenta
#              2026-09-27b a core's tropopause is read across the flow, out
#                          to 2.5 deg on its cyclonic side (THE FOLD): a
#                          PFJ core on the warm lip of a fold beside a cold
#                          low is seeded, not dropped as subtropical air,
#                          and no STJ poleward of it vetoes it -- Helene's
#                          26 Sep 2024 300 mb chart drew no jet at all
#   wind500, wind700, wind850, wind925
#              2026-09-21  a ramp of each level's own and the weak-wind fade
#   jet300     2026-09-21  the polar discs' jet chart, same STJ floors
#              2026-09-21b same relative jet max
#              2026-09-27  same dynamic-tropopause classes and superposition
#              2026-09-27b same fold-aware core read
#   scp, scplm, sigtor, sigtorf
#              2026-09-24  the shear each composite weighs rides as barbs
#                          over its fill (EBWD; sfc-6 km for fixed STP)
#   mslp, tempgrad, surfrh, surfdew, apptemp
#              2026-09-24m the IEM mesonets (HADS, RWIS, SYNOP, USCRN/SCAN)
#                          are folded in after the METARs, in every engine
#                          that calls ingest_surface_obs; with station
#                          models on, they plot in the METARs' gaps
#   mslp, forecast_maps.py:mslp
#              2026-09-27  the surface chart's barbs are the thickness chart's
#                          count (weather_maps.standard_barb_skip) in every
#                          engine: the US Overview had ninety across and no
#                          isobar could be seen. anomaly_maps answers to
#                          "mslp" too and did not change, so it keeps its mark
#              2026-09-27b the surface chart doubles that: twice the
#                          thickness chart's barbs (surface_barb_skip)
#              2026-09-29  the key under every surface plate names every
#                          layer on it -- H/L, isotherms, barbs -- not the
#                          isobars alone (weather_maps.surface_layer_keys).
#                          The round polar discs, ecmwf_od and deepmind_fgn
#                          answer to "mslp" and were not touched, so they are
#                          held at the mark they had
#
# A "script:subcommand" entry is ONE engine's chart and wins over the bare
# subcommand for that engine. The bare word is every engine that answers to
# it -- twelve of them answer to "mslp" -- and bumping it for a change to one
# retires the other eleven's frames, which are already right, at up to an
# hour and a half of rendering a fan.
CHART_EPOCH = {"thickness": "2026-09-19c", "mslp": "2026-09-29",
               "anomaly_maps.py:mslp": "2026-09-24m",
               "arctic_polar.py:mslp": "2026-09-27b",
               "antarctica_polar.py:mslp": "2026-09-27b",
               "ecmwf_od.py:mslp": "2026-09-27b",
               "deepmind_fgn.py:mslp": "2026-09-27b",
               "tempgrad": "2026-09-24m", "surfrh": "2026-09-24m",
               "surfdew": "2026-09-24m", "apptemp": "2026-09-24m",
               "forecast_maps.py:mslp": "2026-09-29",
               "slpprecip": "2026-09-19", "cprecip": "2026-09-19",
               "ceil": "2026-09-19", "vis": "2026-09-19",
               "wind300": "2026-09-27b", "wind200": "2026-09-27b",
               "jet300": "2026-09-27b",
               "wind500": "2026-09-21", "wind700": "2026-09-21",
               "wind850": "2026-09-21", "wind925": "2026-09-21",
               "scp": "2026-09-24", "scplm": "2026-09-24",
               "sigtor": "2026-09-24", "sigtorf": "2026-09-24",
               # the WV vorticity charts' isotherm numbers went house cyan
               "500wv": "2026-10-02w", "500wvup": "2026-10-02w",
               "500wvlo": "2026-10-02w"}

# forecast_maps' precip and snow AMOUNT charts, 2026-09-30p: each prints its
# own amount at spots across the map, in its band's color wrapped in black
# (forecast_maps._stamp_amounts; Evan, at Total Precip Accumulation: "have
# something similar for precip charts"). forecast_maps' own entries only --
# no other engine draws these.
for _sub in ("ptotal", "p6", "p12", "p24",
             "sn6", "sn12", "sn24", "sntot", "snk6", "snk12", "snk24",
             "snktot", "fzra", "snod", "snowchg",
             "ensqpf", "spreadqpf",
             "hrefpmm", "hrefpmm3", "hreflpmm", "hreflpmm3", "hrefavg",
             "hrefavg3", "srefqpf3", "srefqpf6", "srefqpf12", "srefqpf24",
             "srefqpfmax24", "srefsnow24"):
    CHART_EPOCH[f"forecast_maps.py:{_sub}"] = "2026-09-30p"
del _sub

# ...AND THE CHANGE THAT IS ONE ENGINE'S WHOLE CATALOG.
#
# Between a single product and the entire app sits the case that actually
# keeps happening: an engine changes what it is BUILT FROM, and every chart it
# draws moves at once while no other engine's does. Listing forty subcommands
# would be forty chances to forget one, and EPOCH_ALL would re-render the
# world to fix North America.
#
#   weather_maps.py 2026-09-19  the CONUS blend's high-res rung became the
#                               RRFS 3 km -- aloft in place of the NAM nest,
#                               at the surface in place of the HRRR -- so
#                               every native CONUS analysis is drawn off a
#                               different model than the frames on disk.
#   forecast_maps.py 2026-09-19  the FrostByte Blend became a COMPOSITE --
#                                 the RRFS 3 km feathered over the GFS rather
#                                 than one model picked by lead -- so every
#                                 blended frame is different DATA, and the
#                                 ones built in the hour before that landed
#                                 also carry the wrong model in their title
#                                 (the title string was built before the
#                                 fetch; see weather_maps.FRAME_MODEL_SWAP).
#                                 The argv did not change with it, so without
#                                 this they would answer for the new chart
#                                 for ever -- and on a --run-pinned fan,
#                                 literally for ever.
#   forecast_maps.py 2026-09-20  every forecast product now says WHICH RUN
#                                 drew it -- 'GFS INIT 00Z' ahead of the hour
#                                 and the valid time, on the blue row and on
#                                 the plate's chip. Only the surface chart
#                                 carried it before, so every other frame on
#                                 disk says when it is FOR and never when it
#                                 was MADE. Furniture, not data -- but
#                                 furniture on ONE engine's catalog, which is
#                                 what this table is for rather than EPOCH_ALL.
#   arctic/antarctica_forecast_maps.py
#                    2026-09-20  the same stamp, on the two polar drivers that
#                                 run fm's products without going through
#                                 fm.main().
SCRIPT_EPOCH = {"weather_maps.py": "2026-09-19-rrfs",
                "forecast_maps.py": "2026-09-20-runstamp",
                "arctic_forecast_maps.py": "2026-09-20-runstamp",
                "antarctica_forecast_maps.py": "2026-09-20-runstamp"}

# ...AND THE CHANGE THAT IS NOT ONE CHART.
#
# Some of what a frame shows is not the product at all -- it is the frame
# around it. The minimal header is drawn for every chart this rota and the fan
# rota build, so a change to it lands on all of them at once, and there is no
# subcommand to list. EPOCH_ALL is that: a mark every key carries, bumped when
# the furniture changes rather than the data.
#
# It is the expensive one. A per-chart bump retires one product's frames; this
# retires the whole catalog and every fan, which is the rest of a day of
# rendering -- so it is for a change you can see on every chart, and Evan says
# so (2026-09-19, of the forecast hour leaving the white title: "re render them
# now").
#
#   2026-09-19 the forecast hour reads once, in the blue row (FHxxx), and no
#              longer in the title beside it
#   2026-09-28 the key stands down the right side of the map in the pane look
#              (weather_maps._pane_key_right), and the band under the map it
#              left is trimmed away -- every chart with a color key
#   2026-09-30 the label type: contour numbers 10 pt bold in a 2.6 px casing
#              (isotherm numbers white), city names FrostByte cyan, METAR
#              plots 5 pt, and the save-time declutter that hides or re-places
#              a number the frame cuts or a plot buries -- every chart (Evan:
#              "yeah bump it")
#   2026-10-01 city names ice #AEE6FF in black (weather_maps.CITY_STYLE), on
#              every chart that names a city; and on every surface analysis
#              drawn with station models, the gridded barbs, the lattice
#              temperature stamps and the county lines stand down for them
#              (weather_maps.stations_carry) -- Evan: "do 1 and 2 and bump
#              the epoch"
#   2026-10-01b counties leave the sector tier of every gridded chart,
#              analysis and forecast; the hazard charts keep theirs
#              (weather_maps._draw_us_counties subject=True). Minutes after
#              the "a" bump, so the frames it retires are few.
#   2026-10-02   every upper-air chart's key names each layer on it, the
#                vort-max stamps are half the ink, and Evan asked for every
#                chart to be done over ("all charts should be done over")
EPOCH_ALL = "2026-10-02"


def refresh_s(region_key):
    return REFRESH_S.get(region_key, DEFAULT_REFRESH_S)


def epoch(argv):
    """The epoch marks a command's key carries: the one every chart carries
    (EPOCH_ALL) and this chart's own, if it has one (see CHART_EPOCH).

    ``argv`` is the whole command, interpreter first; the subcommand is the
    first argument after the script. An engine-wide mark (SCRIPT_EPOCH) rides
    alongside them both, because "everything this program draws changed" is
    its own kind of change. One engine's own entry ("script.py:subcommand")
    wins over the subcommand's. A command too short to name a script is not a
    chart and carries nothing."""
    if len(argv) < 2:
        return []
    sub = str(argv[2]) if len(argv) > 2 else ""
    script = os.path.basename(str(argv[1]))
    marks = [f"@all-{EPOCH_ALL}"] if EPOCH_ALL else []
    engine = SCRIPT_EPOCH.get(script)
    if engine:
        marks.append(f"@{script}-{engine}")
    mark = CHART_EPOCH.get(f"{script}:{sub}") or CHART_EPOCH.get(sub)
    if mark:
        marks.append(f"@{mark}")
    return marks


def key(command):
    """The chart a command describes: the script and every argument, without
    the interpreter in front (the dev tree and the installed app run the same
    chart with different pythons), and the chart's epoch when it has one."""
    argv = [str(a) for a in (command or [])]
    if len(argv) < 2:
        return ""
    return " ".join([os.path.basename(argv[1])] + argv[2:] + epoch(argv))


def reported(log_text):
    """Every product the child said it saved, in save order, once each."""
    out, seen = [], set()
    for ln in str(log_text or "").splitlines():
        for pat in _SAVED:
            m = re.search(pat, ln, re.IGNORECASE)
            if m:
                hit = m.group(1).strip()
                if hit not in seen:
                    seen.add(hit)
                    out.append(hit)
                break
    return out


def index_path(root):
    return os.path.join(root, INDEX_NAME)


def load(root):
    try:
        with open(index_path(root), "r", encoding="utf-8") as f:
            idx = json.load(f)
    except (OSError, ValueError):
        return {}
    return idx if isinstance(idx, dict) else {}


def save(root, idx):
    """Written whole and renamed into place: the page reads this file on
    every refresh, and half a file is an empty page."""
    path = index_path(root)
    tmp = path + ".tmp"
    try:
        os.makedirs(root, exist_ok=True)
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(idx, f, indent=1, sort_keys=True)
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def register(root, k, paths, label="", now=None):
    """File what a build made under its key. Only paths that exist are kept;
    a build that made nothing files nothing and returns None (the caller
    books that as a failure — exit 0 is not a chart)."""
    keep = [os.path.abspath(p) for p in (paths or []) if p and os.path.exists(p)]
    if not k or not keep:
        return None
    idx = load(root)
    rec = {"paths": keep, "at": float(now if now is not None else time.time()),
           "label": str(label or "")}
    idx[k] = rec
    # Records whose charts are gone (the scratch is swept by age) go with them.
    for other in [o for o, r in idx.items()
                  if not any(os.path.exists(p) for p in (r or {}).get("paths", []))]:
        idx.pop(other, None)
    save(root, idx)
    return rec


def lookup(root, k, max_age=None, now=None, idx=None):
    """The built chart for this key, or None. With `max_age`, only one still
    current — without it, whatever is there: a chart an hour old is a better
    thing to look at while the next one renders than a black pane."""
    rec = (idx if idx is not None else load(root)).get(k)
    if not isinstance(rec, dict):
        return None
    paths = [p for p in rec.get("paths") or [] if os.path.exists(p)]
    if not paths:
        return None
    at = float(rec.get("at") or 0.0)
    if max_age is not None:
        if (now if now is not None else time.time()) - at > max_age:
            return None
    return {"paths": paths, "at": at, "label": rec.get("label", "")}


def cooldown(fails, k, now=None):
    """Book one more failure for `k` in the ledger `fails`
    ({key: (count, not_before)}); returns the wait in seconds."""
    n = fails.get(k, (0, 0.0))[0] + 1
    wait = min(FAIL_COOLDOWN_S * n, FAIL_COOLDOWN_MAX_S)
    fails[k] = (n, (now if now is not None else time.time()) + wait)
    return wait


def pick(candidates, root, max_age, fails=None, now=None):
    """The next chart to build from `candidates` ([(key, ...)], the one on
    screen first), skipping anything cooling down:

      1. the chart ON SCREEN, if it is not current;
      2. the first chart that has NEVER been built -- a black pane is worse
         than an old chart, and the walk is the row's whole catalog now, so
         "first stale in order" would re-render the head of the list every
         hour and never reach its tail;
      3. the STALEST of the rest.
    """
    now = now if now is not None else time.time()
    fails = fails or {}
    idx = load(root)
    stale = []
    for n, cand in enumerate(candidates):
        k = cand[0]
        if not k or now < fails.get(k, (0, 0.0))[1]:
            continue
        if lookup(root, k, max_age=max_age, now=now, idx=idx) is not None:
            continue
        old = lookup(root, k, idx=idx)
        if n == 0 or old is None:
            return cand
        stale.append((old["at"], n, cand))
    return min(stale)[2] if stale else None
