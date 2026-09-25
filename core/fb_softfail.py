#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte soft-failure ledger -- what a run lost while still exiting 0.

THE PROBLEM. A product is a stack of layers, and almost every layer is drawn
inside a broad catch so that one bad field cannot take the whole chart down.
That is the right call: a 300 mb map with no jet hatching is worth having, and
a traceback instead of a map is not. But the catch is where the story ends. The
engine writes

    logging.warning(f"Jet max hatching skipped: {e}")

the run carries on, savefig succeeds, the process exits 0, and the rota records
a clean run. The only evidence that a layer is missing is the warning, which
scrolled past in a log nobody reads, and the PNG itself, which you have to open
and look at to notice the absence of something that was never labeled. Counted
across the tree there are ~7,000 broad handlers in non-test source and ~2,500
of them say nothing at all. "Verify by census, not by exit code" is the working
rule precisely because exit code carries no information here.

WHAT THIS ADDS. One process-wide ledger and a sidecar file. A layer that fails
records itself; when the figure is saved, anything recorded since the last save
is written next to it as ``<output>.softfail.json``. The census stops being
something you perform on the output tree afterward and becomes something the
run performs on itself.

Nothing about the existing behavior changes. A recorded loss is still swallowed
or still logged exactly as before -- this module only remembers. A run that
loses a layer still exits 0 unless FB_STRICT_LAYERS says otherwise (below), so
the rotas keep working the day this lands.

TWO WAYS IN, MATCHING THE TWO SHAPES ALREADY IN THE TREE
--------------------------------------------------------
Sites that swallow silently take the context manager, which replaces the
try/except entirely::

    with fb_softfail.layer("jet max hatching", level=300):
        ax.contourf(...)

Sites that already catch and log take one added line, so the diff is additive
and the existing message is untouched::

    except Exception as e:
        fb_softfail.note("jet max hatching", e, level=300)
        logging.warning(f"Jet max hatching skipped: {e}")
        return None

COSMETIC VERSUS LAYER
---------------------
Not every soft catch is a lost layer. ``barb_style`` applies a contrast rim to
a barb collection and swallows failure; a barb without its rim is a barb, and a
chart is not degraded by its absence. Recording those at the same weight as a
missing jet field would bury the signal in exactly the noise this exists to cut
through. So there are two weights:

  * ``layer()`` / ``note()``  -- something a reader would look for and not find.
    Marks the run degraded.
  * ``cosmetic()`` / ``note_cosmetic()`` -- polish that failed. Recorded, since
    a pattern of them is worth seeing, but the run is not degraded.

The distinction is a judgment call made at the call site by the person who
knows what the layer is worth. When in doubt it is a layer: a false degraded
flag costs a glance at a sidecar, and a false clean flag costs the thing this
module exists to prevent.

WHEN THE SIDECAR IS WRITTEN
---------------------------
``attach(out_path)`` flushes the ledger into ``<out_path>.softfail.json`` and
clears it, so each figure carries its own losses and the next figure starts
clean. weather_maps.save_map_buf calls it, so every product on that path is
covered without touching the product. The writers that save a figure without
it call attach() themselves: weather_maps' upper-air pipeline and surface RH /
dewpoint charts, forecast_maps' 300/200 mb jets and surface charts, and
antarctica_polar's _finish. A product that saves some other way (the state
maps, the tropical charts) writes no sidecar; its losses still reach the exit
census line. A clean figure writes no sidecar at all: absence of the
file means nothing was lost, which keeps the output tree readable and makes
"find every degraded product today" a plain find(1).

Losses recorded before any figure is saved (a fetch that came back short, say)
attach to the first figure that follows, which is the honest place for them --
that is the figure they damaged.

STRICT MODE
-----------
``FB_STRICT_LAYERS=1`` makes a layer-bearing loss fatal at ``report()``: the
census prints and the process exits 1. That is for a deliberate "prove this
build is whole" run of a product from a shell, NOT for the rotas -- a rota
whose job is to publish something rather than nothing is right to publish the
chart with a layer missing and say so. Off by default for that reason, and
nothing in the tree (no lane, CI job or script) sets it.

It must never reach a product that the GUI or the batch runner starts: both
read a nonzero exit as "Failed.", and the GUI then never previews the chart
the run did write. So fb_limits.child_env() and qt_environment(), which every
spawned render's environment is built from, drop the variable -- a shell that
exported it for a proof run can still launch the app from the same prompt.

``FB_SOFTFAIL=0`` disables recording outright. The ledger is a few dict appends
and cannot plausibly cost anything, but a product that needs to be certain it
is not being watched has the switch.

NEVER RAISES
------------
Every public function here swallows its own errors. This module lives inside
failure paths; a ledger that can itself throw would turn a missing hatch into a
crash, which is the precise outcome the broad catches were protecting against.
"""

from __future__ import annotations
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

import atexit
import json
import os
import sys
import threading
import traceback
from datetime import datetime, timezone

__all__ = [
    "layer", "cosmetic", "note", "note_cosmetic", "record",
    "note_current", "note_cosmetic_current",
    "attach", "follow", "entries", "degraded", "census", "reset", "report",
    "enabled", "strict", "totals", "checkpoint", "since", "merge",
]

# Kinds, in the order a reader cares about them.
LAYER = "layer"
COSMETIC = "cosmetic"

_LOCK = threading.Lock()
_LEDGER: list[dict] = []          # losses since the last attach()
_TOTALS = {LAYER: 0, COSMETIC: 0}  # process lifetime, for the exit census
# Every LAYER name lost in the process lifetime, first seen first, for the exit
# census. Kept apart from _LEDGER because attach() clears that one at every
# save, and a census read from it named nothing for exactly the products that
# are wired to write sidecars. A dict, not a list: a twelve-frame fan losing
# the same layer every hour is one name, and the size is bounded by how many
# distinct layers exist rather than by how long the process runs.
_LOST_NAMES: dict = {}
_MAX_NAMES = 200


def _truthy(name, default=False):
    """Env flag read the way the rest of the tree reads them; never raises."""
    try:
        raw = os.environ.get(name)
        if raw is None:
            return default
        return raw.strip().lower() not in ("", "0", "no", "off", "false")
    except Exception:
        return default


def enabled():
    """False when FB_SOFTFAIL is switched off. Recording is a no-op then."""
    return _truthy("FB_SOFTFAIL", True)


def strict():
    """True when a lost layer should end the process nonzero at report()."""
    return _truthy("FB_STRICT_LAYERS", False)


def _product_now():
    """The running script's name, matching fb_paths.output_dir's default.

    Reads __main__.__file__ and falls back to sys.argv[0]. Only right while the
    script is still running: CPython deletes __main__.__file__ once the script
    body has finished, before the atexit handlers run -- which is exactly when
    report() prints -- so every census line used to say 'misc'. See _product()."""
    try:
        import __main__
        f = getattr(__main__, "__file__", None)
        if f:
            return os.path.splitext(os.path.basename(f))[0]
    except Exception:
        pass
    try:
        arg0 = sys.argv[0] if sys.argv else ""
        # '-c' and '' (an interactive or embedded interpreter) name nothing.
        if arg0 and arg0 not in ("-c", "-") and not arg0.startswith("-"):
            return os.path.splitext(os.path.basename(arg0))[0] or "misc"
    except Exception:
        pass
    return "misc"


# Snapshot at import. Products import this module at the top of the script,
# while __main__.__file__ still exists; by the time report() runs at exit it
# does not.
_PRODUCT = _product_now()


def _product():
    """The product name taken at import, re-read if that found nothing."""
    return _PRODUCT if _PRODUCT != "misc" else _product_now()


def _where(depth):
    """'<file>:<line>' of the caller, so an entry points at the layer, not here."""
    try:
        frame = sys._getframe(depth)
        return "%s:%d" % (os.path.basename(frame.f_code.co_filename), frame.f_lineno)
    except Exception:
        return "?"


def _describe(exc):
    """'KeyError: u' -- the type is the useful half, so it always leads."""
    try:
        text = str(exc).strip().replace("\n", " ")
        name = type(exc).__name__
        return "%s: %s" % (name, text[:300]) if text else name
    except Exception:
        return "?"


def _remember_name(name):
    """Add a lost layer's name to the process census. Caller holds _LOCK."""
    if name in _LOST_NAMES:
        _LOST_NAMES[name] += 1
    elif len(_LOST_NAMES) < _MAX_NAMES:
        _LOST_NAMES[name] = 1


def record(kind, name, exc=None, _depth=2, **ctx):
    """Append one loss to the ledger. The low-level entry point; prefer
    layer()/cosmetic()/note(). Returns the entry, or None if disabled."""
    try:
        if not enabled():
            return None
        entry = {
            "kind": kind if kind in (LAYER, COSMETIC) else LAYER,
            "name": str(name),
            "where": _where(_depth),
            "when": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if exc is not None:
            entry["error"] = _describe(exc)
            tb = getattr(exc, "__traceback__", None)
            if tb is not None:
                try:
                    frames = traceback.extract_tb(tb)
                    if frames:
                        last = frames[-1]
                        entry["raised"] = "%s:%d" % (os.path.basename(last.filename),
                                                     last.lineno)
                except Exception:
                    pass
        if ctx:
            try:
                # Keep the sidecar JSON-clean: anything exotic becomes its repr.
                entry["ctx"] = {k: (v if isinstance(v, (str, int, float, bool, type(None)))
                                    else repr(v)) for k, v in ctx.items()}
            except Exception:
                pass
        with _LOCK:
            _LEDGER.append(entry)
            _TOTALS[entry["kind"]] = _TOTALS.get(entry["kind"], 0) + 1
            if entry["kind"] == LAYER:
                _remember_name(entry["name"])
        return entry
    except Exception:
        return None


def note(name, exc=None, **ctx):
    """Record a lost LAYER at a site that already catches and logs.

    Add beside the existing handler; do not remove the log line. The message a
    person reads in a rota log and the entry a script reads in the sidecar are
    different audiences and both are wanted."""
    return record(LAYER, name, exc, _depth=3, **ctx)


def note_cosmetic(name, exc=None, **ctx):
    """Record lost polish at a site that already catches. See note()."""
    return record(COSMETIC, name, exc, _depth=3, **ctx)


def note_current(name, **ctx):
    """Record the exception currently being handled, without being handed it.

    For the handlers that swallow in one word::

        except Exception:
            pass

    The sweep that gave those a voice replaces ONLY the `pass`. It deliberately
    does not touch the `except` clause, because a good number of them are bare
    `except:` -- which catches BaseException, KeyboardInterrupt included -- and
    rewriting those to `except Exception as e` to get a name to pass would
    change what each one catches. Narrowing a catch is very likely an
    improvement and is certainly a DECISION, not something a mechanical sweep
    gets to make silently across 137 sites. So the clause is left alone and the
    exception is read from the interpreter instead."""
    try:
        exc = sys.exc_info()[1]
    except Exception:
        exc = None
    return record(LAYER, name, exc, _depth=3, **ctx)


def note_cosmetic_current(name, **ctx):
    """note_current(), recorded at cosmetic weight. See note_cosmetic()."""
    try:
        exc = sys.exc_info()[1]
    except Exception:
        exc = None
    return record(COSMETIC, name, exc, _depth=3, **ctx)


class _Catch:
    """Context manager that swallows like the bare handler it replaces, and
    remembers what it swallowed. Exposed as layer() and cosmetic()."""

    __slots__ = ("kind", "name", "ctx", "error")

    def __init__(self, kind, name, ctx):
        self.kind = kind
        self.name = name
        self.ctx = ctx
        self.error = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc is None:
            return False
        # KeyboardInterrupt/SystemExit are not soft failures; let them fly.
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            return False
        self.error = exc
        record(self.kind, self.name, exc, _depth=3, **self.ctx)
        return True    # swallowed, exactly as the `except Exception: pass` did


def layer(name, **ctx):
    """Swallow a failed LAYER and record it.

        with fb_softfail.layer("jet max hatching", level=300):
            ax.contourf(...)

    Marks the run degraded. Use for anything a reader would look for on the
    chart and not find."""
    return _Catch(LAYER, name, ctx)


def cosmetic(name, **ctx):
    """Swallow failed polish and record it, without marking the run degraded.
    Use for rims, shadows, outlines -- absence a reader would not notice."""
    return _Catch(COSMETIC, name, ctx)


def entries():
    """The losses recorded since the last attach(), oldest first."""
    with _LOCK:
        return list(_LEDGER)


def degraded():
    """True when a LAYER-weight loss is pending -- i.e. the next figure saved
    is missing something a reader would look for."""
    with _LOCK:
        return any(e.get("kind") == LAYER for e in _LEDGER)


def totals():
    """Process-lifetime counts by kind, for the exit census."""
    with _LOCK:
        return dict(_TOTALS)


# --- fork-pool workers ------------------------------------------------------
#
# weather_maps.render_hours renders hour 0 here and the rest in a fork Pool.
# A pool worker leaves through os._exit, so its atexit never runs and whatever
# it recorded died with it: a fan that lost the jet hatching on all twelve
# hours used to report "1 layer lost". The worker takes a checkpoint() when a
# frame starts, returns since() with the frame's result, and the parent
# merge()s it. Deltas, not totals: a forked worker inherits the parent's
# counts, and a pool reuses one worker for several frames.

def checkpoint():
    """An opaque marker of this process's census so far, for since()."""
    try:
        with _LOCK:
            return (dict(_TOTALS), dict(_LOST_NAMES))
    except Exception:
        return ({}, {})


def since(mark):
    """What this process lost after `mark` -- a small plain dict that pickles
    across a pool, or None when nothing was lost."""
    try:
        base_totals, base_names = mark
        with _LOCK:
            counts = {k: v - base_totals.get(k, 0) for k, v in _TOTALS.items()}
            names = {k: v - base_names.get(k, 0) for k, v in _LOST_NAMES.items()}
        counts = {k: v for k, v in counts.items() if v > 0}
        names = {k: v for k, v in names.items() if v > 0}
        if not counts:
            return None
        return {"totals": counts, "names": names}
    except Exception:
        return None


def merge(delta):
    """Fold another process's since() into this process's exit census. The
    sidecars need nothing: a worker writes its own frame's sidecar itself."""
    try:
        if not delta:
            return
        with _LOCK:
            for kind, n in (delta.get("totals") or {}).items():
                if kind in (LAYER, COSMETIC) and int(n) > 0:
                    _TOTALS[kind] = _TOTALS.get(kind, 0) + int(n)
            for name, n in (delta.get("names") or {}).items():
                if name in _LOST_NAMES:
                    _LOST_NAMES[name] += int(n)
                elif len(_LOST_NAMES) < _MAX_NAMES:
                    _LOST_NAMES[name] = int(n)
    except Exception:
        pass


def reset():
    """Drop the pending ledger without writing it. For tests, and for a caller
    that has deliberately handled the losses itself."""
    with _LOCK:
        _LEDGER.clear()


def attach(out_path, product=None):
    """Flush the pending ledger into '<out_path>.softfail.json' and clear it.

    Returns the sidecar path if one was written, else None. A figure that lost
    nothing writes nothing -- the absence of the file is the clean signal, and
    it keeps `find output -name '*.softfail.json'` an honest census of the day.

    Called from weather_maps.save_map_buf, so products on that path need do
    nothing. Never raises: a chart that rendered must not fail to be saved
    because its footnote could not be."""
    try:
        with _LOCK:
            pending = list(_LEDGER)
            _LEDGER.clear()
        if not pending:
            return None
        sidecar = "%s.softfail.json" % out_path
        payload = {
            "product": product or _product(),
            "output": os.path.basename(out_path),
            "written": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "degraded": any(e.get("kind") == LAYER for e in pending),
            "lost": pending,
        }
        tmp = sidecar + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
            fh.write("\n")
        os.replace(tmp, sidecar)
        return sidecar
    except Exception:
        return None


def follow(old_path, new_path):
    """Move '<old_path>.softfail.json' to '<new_path>.softfail.json', for a
    figure that was saved under one name and then moved to another.

    An animation renders each hour into a staging folder and moves the PNG
    into the animation folder as frame_NNN.png. Without this the sidecar
    stayed behind under the stage name -- swept into the output dir beside a
    file that does not exist, while the degraded frame carried no marker.
    The 'output' field is rewritten to the new name. Returns the new sidecar
    path, or None when there was none to move. Never raises."""
    try:
        src = "%s.softfail.json" % old_path
        if not os.path.isfile(src):
            return None
        dst = "%s.softfail.json" % new_path
        try:
            with open(src, encoding="utf-8") as fh:
                payload = json.load(fh)
            payload["output"] = os.path.basename(new_path)
            tmp = dst + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.write("\n")
            os.replace(tmp, dst)
            os.remove(src)
        except (OSError, ValueError, TypeError, AttributeError):
            # unreadable JSON: move it as it is rather than lose it
            os.replace(src, dst)
        return dst
    except Exception:
        return None


def census(totals_=None):
    """One line naming what the process lost, or '' when it lost nothing.

        3 layers and 1 cosmetic lost (jet max hatching, 850 mb dewpoint fill, ...)
    """
    try:
        with _LOCK:
            counts = dict(totals_ or _TOTALS)
            names = list(_LOST_NAMES)       # distinct, first seen first
        n_layer = counts.get(LAYER, 0)
        n_cos = counts.get(COSMETIC, 0)
        if not (n_layer or n_cos):
            return ""
        bits = []
        if n_layer:
            bits.append("%d layer%s" % (n_layer, "" if n_layer == 1 else "s"))
        if n_cos:
            bits.append("%d cosmetic" % n_cos)
        line = "%s lost" % " and ".join(bits)
        if names:
            shown = ", ".join(names[:4])
            line += " (%s%s)" % (shown, ", ..." if len(names) > 4 else "")
        return line
    except Exception:
        return ""


def report(stream=None):
    """Print the process census to stderr, and under FB_STRICT_LAYERS exit 1 if
    a layer was lost. Registered at exit; also callable by hand at the end of a
    product's main() when you want the line before other teardown noise."""
    try:
        counts = totals()
        if not (counts.get(LAYER) or counts.get(COSMETIC)):
            return 0
        line = census(counts)
        if line:
            print("⚠️  %s: %s" % (_product(), line),
                  file=stream or sys.stderr, flush=True)
        if counts.get(LAYER) and strict():
            print("FB_STRICT_LAYERS is set -- exiting 1 on a lost layer.",
                  file=stream or sys.stderr, flush=True)
            return 1
        return 0
    except Exception:
        return 0


def _run_skipped_exit_handlers():
    """Run the two standard-library exit handlers os._exit would skip.

    atexit runs LIFO, and a product imports logging (and often multiprocessing)
    BEFORE this module, so their handlers were registered earlier and would
    run AFTER this one -- which os._exit prevents. Without logging.shutdown()
    a buffered handler (a MemoryHandler, a queue listener) loses its tail on
    exactly the run that failed; without multiprocessing's exit function the
    daemonic children are never stopped. Only the modules already imported
    are touched."""
    mp_util = sys.modules.get("multiprocessing.util")
    if mp_util is not None:
        try:
            mp_util._exit_function()
        except Exception:
            pass
    logging_mod = sys.modules.get("logging")
    if logging_mod is not None:
        try:
            logging_mod.shutdown()
        except Exception:
            pass


def _at_exit():
    """Print the census last, and under strict mode make the status say so.

    os._exit rather than sys.exit: CPython IGNORES a SystemExit raised inside an
    atexit callback -- it prints "Exception ignored in atexit callback" and
    still exits 0, which is the exact silence this module exists to break. The
    cost of os._exit is that it skips every handler still waiting to run, so
    the ones that matter are run by hand first (see
    _run_skipped_exit_handlers) and the streams are flushed."""
    code = report()
    if code:
        _run_skipped_exit_handlers()
        try:
            sys.stderr.flush()
            sys.stdout.flush()
        except Exception:
            pass
        os._exit(code)


atexit.register(_at_exit)
