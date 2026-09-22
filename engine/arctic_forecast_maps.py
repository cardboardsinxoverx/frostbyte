#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FROSTBYTE — Arctic Forecast Charts
==================================
A thin companion to ``arctic_weather_maps.py`` that drives the multi-model
forecast suite in ``forecast_maps.py`` over the Arctic domains, instead of
writing a second 1400-line adapter.

HOW IT WORKS (the layering)
---------------------------
``forecast_maps.py`` is already region-driven: every product reads ``wm.EXTENT``
at call time and subsets whatever global model it fetched to that box. So all we
do is:

  1. ``arc._apply_region_patches(domain)`` — set the Arctic ``wm.EXTENT`` (and
     ``arc.ARC_EXTENT`` for the station filter) and the research-station overlay.
     Unlike the Antarctic parent, NO hemisphere flips are installed — the base
     engine's vorticity sign and trough/ridge scan are already NH-correct. This
     also repoints a couple of data fetchers...

  2. ``fm._apply_model_patches()`` — ...which this immediately OVERRIDES, handing
     ALL forecast data back to ``forecast_maps`` at the correct forecast hour
     (its ``thickness`` product self-manages ``fetch_precip_rate``, so nothing
     from step 1 leaks a stale hour). The Arctic extent and stations from step 1
     survive untouched.

  3. Redirect ``wm.OUTPUT_DIR`` to ``output/arctic/<domain>/`` so fm's
     region-agnostic ``fcst_<model>_*`` filenames can't collide with the CONUS
     forecast PNGs (or with each other across domains).

GLOBAL MODELS ONLY
------------------
Only ``gfs`` (default) and ``ecmwf`` are offered: NAM / HRRR / NAM-3km / RAP are
CONUS-gridded and have no Arctic data. The CAM-imagery / HRRR-tracer products
(refc, simsat, simwv, smoke, smokecol) are hrrr/nam3k-gated and are skipped by
``all``; you can still request them individually (they'll no-op). cprecip and
haboob DO run on gfs, so ``all`` includes them.

SAME ARCTIC CAVEATS AS THE ANALYSIS ADAPTER
-------------------------------------------
  * PlateCarree (Tier 1): sectors stretch east-west toward the pole.
  * Interior MSLP over the Greenland ice sheet is a sub-ice-sheet reduction
    artifact.
  * Titles route through ``fm._title`` (wrapped here to read the domain name);
    the one exception is fm's own surface ``mslp`` header, which still says
    "CONUS" — for a properly-titled Arctic surface forecast use the analysis
    adapter's forecast-hour mode instead:
        python arctic_weather_maps.py mslp --domain GR --fhr 24

USAGE
-----
    python arctic_forecast_maps.py mslp --domain GR --fhr 24
    python arctic_forecast_maps.py wind300 --domain GS --fhr 48
    python arctic_forecast_maps.py slpprecip --domain BK --fhr 0-72/6 --animate
    python arctic_forecast_maps.py pwat --domain LP --model ecmwf --fhr 24
    python arctic_forecast_maps.py all --domain GR --fhr 24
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
import sys
import shutil
import logging
import argparse
from datetime import datetime, timedelta, timezone

import weather_maps as wm
import forecast_maps as fm
import arctic_weather_maps as arc

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

# Global-coverage models only (polar data). fm's other keys are CONUS grids.
GLOBAL_MODELS = ('gfs', 'ecmwf')

# CAM-imagery / HRRR-tracer products (hrrr/nam3k-gated in fm) — no Arctic
# data. Skipped by `all`; still reachable individually so the CLI never lies
# about what exists, they just fall through fm's own model gating. cprecip
# and haboob are NOT here: both run on the default gfs (ACPCP / gust+dryness
# gates are global fields), so `all` renders them over the Arctic box.
POLAR_DEAD = {'refc', 'simsat', 'simwv', 'smoke', 'smokecol'}

OUTPUT_BASE = os.path.join(os.getcwd(), 'output', 'arctic')


def _arctic_title(product):
    """Replacement for fm._title so on-map titles read the Arctic domain
    instead of the hardcoded 'CONUS'. Covers every product that routes through
    fm._title (all but fm's own surface-mslp header)."""
    return (f"{fm._md()['label']} F{fm.FHR:03d} Forecast — "
            f"{arc.DOMAIN_NAME}: {product}")


def _apply_patches(domain, model):
    """Point weather_maps + forecast_maps at the Arctic domain and a global
    model. Order matters — see the module docstring."""
    arc._apply_region_patches(domain)      # Arctic extent + NH physics + stations
    fm.MODEL = model
    fm._apply_model_patches()              # fm reclaims all forecast data fetchers
    # Every chart says which CYCLE it came out of, beside its valid time -- the
    # same stamp fm.main() installs, which this driver never reaches because it
    # runs fm's products directly (see weather_maps.RUN_STAMP_HOOK).
    wm.RUN_STAMP_HOOK = fm._run_stamp_text

    # CRITICAL: fm's fetchers pull a hardcoded CONUS `BOX` for the NCSS/grib
    # request (wm.EXTENT only crops the DISPLAY — that's why apply_sector works
    # inside CONUS but a whole other continent renders as a collapsed constant
    # field). Redirect the fetch box to the buffered Arctic domain so every
    # fm fetcher (upper-air, surface, precip, grib) pulls the right region.
    n, s, w, e = arc._clamped_box(arc.ARC_EXTENT)
    fm.BOX = dict(north=n, south=s, west=w, east=e)

    fm._title = _arctic_title           # de-CONUS the titles
    out_dir = os.path.join(OUTPUT_BASE, domain.lower())
    os.makedirs(out_dir, exist_ok=True)
    wm.OUTPUT_DIR = out_dir                 # isolate from the CONUS forecast PNGs


def main():
    parser = argparse.ArgumentParser(
        description="FROSTBYTE Arctic Forecast Charts (global models)")

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--domain', default='GR', metavar='CODE',
                        help="domain: " + ", ".join(
                            f"{k} ({v['name']})" for k, v in arc.DOMAINS.items()))
    common.add_argument('--model', default='gfs', metavar='NAME',
                        help="global model: " + ", ".join(
                            f"{k} ({fm.MODELS[k]['label']}, to F{fm.MODELS[k]['max_fhr']:03d})"
                            for k in GLOBAL_MODELS))
    common.add_argument('--fhr', default='24', metavar='SPEC',
                        help="forecast hour(s): '24', '0,24,48', or '0-120/24' "
                             "(range step defaults to 6). Clamped to the model max.")
    common.add_argument('--run', default='latest', metavar='YYYYMMDDHH',
                        help="pin a specific model cycle instead of the newest.")
    common.add_argument('--animate', action='store_true',
                        help="render the --fhr range as animation frames and emit "
                             "the ANIM_* manifest for the GUI flip-player.")
    common.add_argument('--fps', default='8', metavar='N',
                        help="animation playback rate (with --animate)")

    prods = [k for k in fm.COMMANDS] + ['all']
    sub = parser.add_subparsers(dest='command', required=True, help='Map type target')
    for name in prods:
        tag = '  [no polar data]' if name in POLAR_DEAD else ''
        sub.add_parser(name, help=(name + tag), parents=[common])

    args = parser.parse_args(['mslp'] if len(sys.argv) == 1 else None)

    code = str(getattr(args, 'domain', 'GR')).upper()
    if code not in arc.DOMAINS:
        logging.warning(f"Unknown domain '{code}'; falling back to GR. "
                        f"Valid: {', '.join(arc.DOMAINS)}")
        code = 'GR'

    model = str(getattr(args, 'model', 'gfs')).lower().strip()
    if model not in GLOBAL_MODELS:
        logging.warning(f"Model '{model}' has no Arctic coverage; using gfs. "
                        f"(Global models: {', '.join(GLOBAL_MODELS)})")
        model = 'gfs'

    _apply_patches(code, model)
    logging.info(f"Domain: {code} — {arc.DOMAIN_NAME}  extent={arc.ARC_EXTENT}  model={model}")

    # --run pin (mirror fm.main's parse) then resolve the cycle.
    run_spec = str(getattr(args, 'run', 'latest') or 'latest').strip().lower()
    if run_spec not in ('', 'latest'):
        try:
            fm.RUN_PIN = datetime.strptime(run_spec, '%Y%m%d%H').replace(tzinfo=timezone.utc)
        except ValueError:
            logging.error(f"--run needs a date and hour like 2026072812 (got '{run_spec}').")
            sys.exit(2)

    hours = fm._parse_fhr_spec(args.fhr, fm.MODELS[model]['max_fhr'])
    try:
        fm._resolve_run()
    except Exception as e:
        logging.error(f"Couldn't work out which {fm._md()['label']} run to use: {e}")
        sys.exit(1)

    # Same one-shot preflights as fm.main(): snap hours onto what the feed
    # posts (off-cadence GFS/ECMWF hours would render mislabeled neighbors)
    # and explain the p6/p12/p24 window floor ONCE instead of skipping every
    # frame with an INFO note and exiting 0 with no output.
    hours = fm._preflight_hours(hours, args.command)
    if not hours:
        fm._explain_no_hours(args.command)
        sys.exit(1)
    if args.command in fm._WINDOW_FLOOR:
        need, menu = fm._WINDOW_FLOOR[args.command]
        if max(hours) < need or need > fm._cycle_max_fhr():
            fm._explain_window_floor(need, menu)
            sys.exit(1)

    # Multi-hour THREDDS politeness: declare the whole valid-time window so the
    # fetchers pull each level's range in one request (same trick as fm.main).
    if (len(hours) > 1 and fm.RUN_DT is not None
            and fm._md()['kind'] == 'thredds' and fm._md().get('range_cache', True)):
        fm.HOURS_SPAN = (fm.RUN_DT + timedelta(hours=hours[0]),
                         fm.RUN_DT + timedelta(hours=hours[-1]))

    def _dispatch(cmd):
        if cmd == 'all':
            skip = POLAR_DEAD | fm._unsupported_products()
            for name, fn in fm.COMMANDS.items():
                if name in skip:
                    continue
                try:
                    fn()
                except Exception as e:
                    logging.error(f"'{name}' failed: {e}")
        elif cmd in fm.COMMANDS:
            fm.COMMANDS[cmd]()
        else:
            logging.error(f"Command '{cmd}' is invalid.")

    animate = bool(getattr(args, 'animate', False))
    try:
        fps = max(1, int(getattr(args, 'fps', 8) or 8))
    except (TypeError, ValueError):
        fps = 8
    frames_dir, frames = None, []
    if animate:
        if args.command == 'all':
            logging.error("--animate needs a single product, not 'all'.")
            sys.exit(2)
        if len(hours) < 2:
            logging.error("--animate needs a RANGE of hours, e.g. --fhr 0-72/6.")
            sys.exit(2)
        frames_dir = wm.new_frames_dir(
            wm.OUTPUT_DIR, f"anim_arcfcst_{model}_{args.command}")
        # Concurrent-loop guard: render every frame into a PRIVATE staging
        # dir. The old scheme diffed the SHARED output dir by name+mtime, so
        # two animations running at once stole each other's freshly written
        # PNGs -- whichever loop collected first swallowed the other's frame.
        real_out = wm.OUTPUT_DIR
        stage_dir = os.path.join(frames_dir, ".stage")
        os.makedirs(stage_dir, exist_ok=True)
        wm.OUTPUT_DIR = stage_dir

    import time as _time
    t_start = _time.time()
    for i, h in enumerate(hours):
        fm.FHR = h
        fm.VALID_DT = (fm.RUN_DT + timedelta(hours=h)) if fm.RUN_DT else None
        if len(hours) > 1:
            print(f"PROGRESS {0.02 + 0.90 * i / max(len(hours) - 1, 1):.3f} "
                  f"Rendering F{h:03d}...", flush=True)
            print(f"\n===== F{h:03d}"
                  + (f"  (valid {fm.VALID_DT:%a %d %b %HZ})" if fm.VALID_DT else "")
                  + " =====", flush=True)
        os.makedirs(wm.OUTPUT_DIR, exist_ok=True)
        try:
            _dispatch(args.command)
        except Exception as e:
            logging.error(f"F{h:03d} failed: {e}")
            continue
        if animate:
            # Everything in staging is OURS -- no shared-dir diff needed.
            # Frame it, then park the still in the real output dir.
            for fn in sorted(f for f in os.listdir(stage_dir)
                             if f.lower().endswith('.png')):
                dst = os.path.join(frames_dir, f"frame_{len(frames):03d}.png")
                shutil.copy2(os.path.join(stage_dir, fn), dst)
                os.replace(os.path.join(stage_dir, fn),
                           os.path.join(real_out, fn))
                frames.append(dst)
            # Sidecars (e.g. .geo.json click-inspect georefs) follow their
            # parked stills into the real output dir.
            for fn in os.listdir(stage_dir):
                src = os.path.join(stage_dir, fn)
                if os.path.isfile(src):
                    os.replace(src, os.path.join(real_out, fn))

    if animate:
        wm.OUTPUT_DIR = real_out
        try:
            os.rmdir(stage_dir)
        except OSError:
            pass
        if len(frames) >= 2:
            print("PROGRESS 0.95 Encoding animation...", flush=True)
            arc._finish_animation(frames_dir, frames, fps)   # reuse the AU/ARC encoder
        else:
            logging.error("Animation produced fewer than 2 frames; nothing to play.")
            sys.exit(1)
    else:
        # Honest exit status (same rule as fm.main): no chart on disk = the
        # run failed, and the GUI's 'Success.' banner keys off the exit code.
        try:
            produced = any(
                fn.lower().endswith('.png')
                and os.path.getmtime(os.path.join(wm.OUTPUT_DIR, fn))
                >= t_start - 1.0
                for fn in os.listdir(wm.OUTPUT_DIR))
        except OSError:
            produced = False
        if not produced:
            logging.error("No charts were produced — every requested "
                          "product/frame failed (see the errors above).")
            sys.exit(1)


if __name__ == "__main__":
    main()
