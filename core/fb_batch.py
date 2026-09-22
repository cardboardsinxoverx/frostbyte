#!/usr/bin/env python3
"""fb_batch.py — run a saved batch of products with no GUI.

This is what cron / Task Scheduler actually executes. A batch is a named list
of command lines the GUI recorded when you ran those products by hand (see
fb_recipes.py for the data model and why it records commands rather than
picker state); this replays them in order and writes the results to the normal
output tree, so the maps are simply there when you sit down.

  fb_batch.py --list                 what is saved, and when each one runs
  fb_batch.py --batch "Morning"      run one now
  fb_batch.py --batch "Morning" --dry-run    print what would run, run nothing

EXIT CODES, because a scheduler only sees the number:
  0  every step produced something
  1  the batch ran but at least one step failed
  2  the batch could not be run at all (no such batch, nothing saved)

A step that fails does not stop the ones after it. A scheduled morning brief
is worth more with eleven of twelve maps than with the four that came before
the failure.

Output goes wherever the products normally put it. The runner deliberately does
NOT set FROSTBYTE_OUTPUT to a preview scratch: nobody is at the keyboard to
approve a render, so "preview first" makes no sense here.

Each step runs under the same ceilings as a render started from the GUI: its
BLAS/OpenMP pools pinned, background priority, the memory scope where the
platform has one (fb_limits), and its own process group, so the runaway guard
below takes the step's frame-pool workers down with it. An unattended 0600
batch is the situation those ceilings were built for.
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
import argparse
import datetime as dt
import logging
import os
import re
import signal
import subprocess
import sys

import fb_recipes

try:
    import fb_platform
except ImportError:                                   # noqa: BLE001
    fb_platform = None

try:
    import fb_limits
except ImportError:                                   # noqa: BLE001
    fb_limits = None

try:
    import fb_paths
except ImportError:                                   # noqa: BLE001
    fb_paths = None

log = logging.getLogger("fb_batch")

# A single product can legitimately take minutes (a satellite animation builds
# one frame per download). This is a runaway guard, not a deadline.
STEP_TIMEOUT = 60 * 30

# Lines of a failed step's output kept in batch.log -- the same tail the GUI
# shows for a failed run, long enough for a traceback.
TAIL_LINES = 25

# fb_softfail's exit census: "⚠️  us_300jet: 2 layers lost (jet max hatching)".
# A step that printed one still exited 0, and the census is the only place a
# scheduled run says a chart is missing a layer.
_CENSUS_RE = re.compile(r"^\s*⚠️\s+\S+: .*\blost\b")

# NOTHING TO MAKE. A product that can legitimately produce nothing says so on
# this line and exits non-zero for the planners that read exit codes (tc_recon:
# no aircraft has flown the storm). Unread, a nightly recon step on a quiet
# basin wrote "failed (exit 10)" and a twenty-five line tail into batch.log
# every morning, and a scheduled batch that ends with failures is the one thing
# this log exists to make findable.
_NOTHING_RE = re.compile(r"^\s*NOTHING_TO_MAKE\b\s*(.*)$")


def _log_path():
    return os.path.join(fb_recipes.config_dir(), "batch.log")


def _setup_logging(verbose):
    """Log to the console AND to a file, because when this matters most —
    a 0600 cron run — nobody is watching the console."""
    handlers = [logging.StreamHandler(sys.stdout)]
    try:
        handlers.append(logging.FileHandler(_log_path(), encoding="utf-8"))
    except OSError:
        pass                                          # console-only is fine
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=handlers, force=True)


def _enter_app_dir():
    """Run from the app directory, the way the GUI does.

    The GUI launches product scripts by RELATIVE name ("sat.py", "state
    maps/ga_wx_old.py") and its launcher cd's to the app dir before starting it.
    Recorded commands inherit those relative paths, so a batch fired from cron
    -- whose working directory is the user's home -- would fail every step with
    "can't open file". Matching the GUI's cwd is what makes a recorded command
    replayable at all.
    """
    if fb_paths is None:
        return
    try:
        os.chdir(fb_paths.BASE_DIR)
    except OSError as e:
        log.warning("could not enter the app directory %s (%s) — steps using a "
                    "relative script path will fail", fb_paths.BASE_DIR, e)


def _run_step(step, index, total, dry_run=False):
    """Run one recorded command. Returns True on success."""
    title = step.get("title") or "step"
    command = list(step["command"])
    log.info("[%d/%d] %s", index, total, title)
    log.debug("      %s", " ".join(command))
    if dry_run:
        return True

    # The recorded argv starts with whatever interpreter the GUI was running
    # under. That path is wrong the moment the app is reinstalled or moved, and
    # it is always wrong when this runs from cron in the installed layout, so
    # re-point it at the interpreter running THIS script.
    if command and command[0] != sys.executable and _looks_like_python(command[0]):
        command[0] = sys.executable

    base = fb_limits.child_env() if fb_limits is not None else dict(os.environ)
    env = {**base, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1",
           "PYTHONIOENCODING": "utf-8"}
    if fb_limits is not None:
        command = fb_limits.wrap_command(command)
    popen_kw = {}
    if os.name == "posix":
        # Its own process group, so the timeout below reaches pool workers.
        popen_kw["start_new_session"] = True
    elif fb_platform is not None:
        popen_kw["creationflags"] = fb_platform.NO_WINDOW
    try:
        # stderr folded into stdout, the way the GUI's ScriptRunner reads a
        # run: a traceback and fb_softfail's census are both written to
        # stderr, and a log that kept only stdout said "failed (exit 1)" over
        # fifteen lines of progress narration and never why.
        proc = subprocess.Popen(command, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", env=env,
                                **popen_kw)
    except (OSError, ValueError) as e:
        log.error("      could not start: %s", e)
        return False
    if fb_limits is not None:
        fb_limits.renice(proc.pid)
    try:
        output, _ = proc.communicate(timeout=STEP_TIMEOUT)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            output, _ = proc.communicate(timeout=30)
        except Exception:                             # noqa: BLE001
            output = ""
        log.error("      timed out after %s", _duration(STEP_TIMEOUT))
        for line in (output or "").splitlines()[-TAIL_LINES:]:
            log.error("      | %s", line)
        return False

    lines = (output or "").splitlines()
    for line in lines:
        log.debug("      %s", line)
    nothing = next((m.group(1).strip() or "there was nothing to make"
                    for m in (_NOTHING_RE.match(ln) for ln in lines) if m), None)
    if proc.returncode != 0 and nothing is not None:
        log.info("      nothing to make — %s", nothing)
        return True
    if proc.returncode != 0:
        log.error("      failed (exit %d)", proc.returncode)
        for line in lines[-TAIL_LINES:]:
            log.error("      | %s", line)
        return False
    for line in lines:
        if _CENSUS_RE.match(line):
            log.warning("      %s", line.strip())
    log.info("      done")
    return True


def _duration(seconds):
    return ("%d min" % (seconds // 60)) if seconds >= 60 else ("%d s" % seconds)


def _kill_tree(proc):
    """Kill a timed-out step AND everything it started.

    subprocess.run's own timeout kills only the direct child, which left a
    forecast_maps --jobs pool's workers rendering with no parent. The
    descendants are listed before anything dies (once the parent is gone they
    are reparented and no longer look like ours); the process group covers
    POSIX, and the psutil list covers Windows, which has no process groups to
    signal."""
    victims = []
    try:
        import psutil
        victims = psutil.Process(proc.pid).children(recursive=True)
    except Exception:                                 # noqa: BLE001
        pass
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            pass
    for victim in victims:
        try:
            victim.kill()
        except Exception:                             # noqa: BLE001
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _looks_like_python(path):
    """Is argv[0] a Python interpreter, and therefore safe to re-point?

    Splits on BOTH separators rather than using os.path.basename: that only
    understands the host's separator, so a Windows-recorded
    "C:\\FrostByte\\env\\python.exe" read on any other platform comes back
    whole and fails the check. recipes.json is a plain file that can travel
    between machines, so the parsing should not depend on where it is read.
    """
    leaf = str(path).replace("\\", "/").rsplit("/", 1)[-1]
    return leaf.lower().startswith("python")


def run_batch(name, dry_run=False):
    """Run every step of a batch. Returns a process exit code."""
    batch = fb_recipes.get_batch(name)
    if batch is None:
        known = [b["name"] for b in fb_recipes.list_batches()]
        log.error("no batch named %r", name)
        log.error("saved batches: %s", ", ".join(known) if known else "(none)")
        return 2
    steps = batch["steps"]
    if not steps:
        log.error("batch %r has no steps", name)
        return 2

    started = dt.datetime.now()
    log.info("=== batch %r: %d step(s)%s ===",
             name, len(steps), "  [DRY RUN]" if dry_run else "")
    if not dry_run:
        _enter_app_dir()
    failed = [s.get("title") or "step"
              for i, s in enumerate(steps, 1)
              if not _run_step(s, i, len(steps), dry_run)]
    elapsed = (dt.datetime.now() - started).total_seconds()

    if failed:
        log.warning("=== batch %r finished in %.0fs — %d of %d step(s) failed: %s",
                    name, elapsed, len(failed), len(steps), ", ".join(failed))
        if not dry_run:
            _notify(f"FrostByte: {name}",
                    f"{len(steps) - len(failed)} of {len(steps)} products "
                    f"rendered; {len(failed)} failed.")
        return 1
    log.info("=== batch %r finished in %.0fs — all %d step(s) OK",
             name, elapsed, len(steps))
    # No notification for a dry run: nothing was rendered, so telling the user
    # their products are ready would be a lie.
    if not dry_run:
        _notify(f"FrostByte: {name}", f"{len(steps)} products are ready.")
    return 0


def _notify(title, body):
    """Desktop notification, when the platform has one. A scheduled run is
    invisible otherwise -- the whole point is finding the maps waiting."""
    if fb_platform is None:
        return
    try:
        fb_platform.notify(title, body)
    except Exception as e:                            # noqa: BLE001
        log.debug("notify failed: %s", e)


def list_batches():
    batches = fb_recipes.list_batches()
    if not batches:
        print("No batches saved yet. Create one in FrostByte: run a product, "
              "then Settings -> Scheduled batches.")
        return 2
    for b in batches:
        print("{}  ({} step{}, {})".format(
            b["name"], len(b["steps"]), "" if len(b["steps"]) == 1 else "s",
            fb_recipes.describe_schedule(b.get("schedule"))))
        for s in b["steps"]:
            print("    - {}".format(s.get("title") or "step"))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Run a saved FrostByte product batch with no GUI.")
    ap.add_argument("--batch", metavar="NAME", help="the batch to run")
    ap.add_argument("--list", action="store_true",
                    help="list saved batches and exit")
    ap.add_argument("--dry-run", action="store_true",
                    help="print the steps without running them")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="log each product's own output too")
    args = ap.parse_args(argv)

    _setup_logging(args.verbose)
    if args.list:
        return list_batches()
    if not args.batch:
        ap.error("give --batch NAME, or --list to see what is saved")
    return run_batch(args.batch, dry_run=args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
