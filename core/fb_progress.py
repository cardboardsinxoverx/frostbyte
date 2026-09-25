"""FrostByte — run narration. What a long product is doing, while it does it.

The written products (the city forecast discussion, the TC discussion) spend
most of their runtime on things the user cannot see: a dozen HTTP feeds, a GFS
GRIB sample per forecast hour, two vision calls, then a model write that can
sit silent for a minute. Before this module the job terminal showed a couple of
coarse lines and then nothing, and a slow feed was indistinguishable from a
hang.

TWO SINKS, ONE CALL SITE. A product just calls `step()` and `note()`; where the
lines land depends on how it was started:

  * As a subprocess (the normal GUI job, or a bare CLI run) they go to stdout.
    `step()` prints the GUI's PROGRESS protocol — `PROGRESS <frac> <label>` —
    which the job card parses into the progress bar, the status line and a
    `-> label` entry in its terminal. `note()` prints a plain indented detail
    line, which the terminal shows verbatim.

  * Inside the GUI itself (the draft/review loop drafts in-process, because a
    conversation cannot survive a subprocess exiting between rounds) there is
    no stdout to read. The GUI installs a sink with `set_sink()` and the same
    calls are delivered to the job card directly.

THE SINK IS PER-THREAD, and that is the point: the GUI drafts each discussion
on its own worker thread, so two reviews running at once cannot narrate into
each other's card.

NOTE ON THE PROTOCOL. `frac` is 0-1, not a percentage — that is what
frostbyte_gui's `^PROGRESS\\s+([0-9.]+)\\s+(.*)$` expects, and what every other
FrostByte product emits. A "PROGRESS: 45" style line matches nothing, moves no
bar, and lands in the terminal as raw text.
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
import threading

_local = threading.local()


def set_sink(fn):
    """Send THIS thread's narration to `fn(frac, msg, kind)` instead of stdout.

    `frac` is None for a detail line; `kind` is "step" or "note". Returns the
    previous sink so a caller can restore it — use try/finally, because a sink
    left installed on a pooled thread would narrate the next job into a dead
    card.
    """
    prev = getattr(_local, "sink", None)
    _local.sink = fn
    return prev


def mute(on=True):
    """Silence this thread entirely. For `--json`, whose stdout belongs to the
    payload alone: a PROGRESS line ahead of the JSON is what broke `| jq`."""
    _local.muted = bool(on)


def span(lo=0.0, hi=1.0):
    """Remap this thread's fractions into [lo, hi].

    For a product that runs as the TAIL of a longer job — the city discussion
    written by `7dayrome.py --discussion` after the poster already saved — so
    its first step does not yank the bar back to 10%.
    """
    _local.span = (float(lo), float(hi))


def reset():
    """Drop this thread's sink, span and mute. Belt and braces for worker
    threads that get reused."""
    for attr in ("sink", "span", "muted"):
        if hasattr(_local, attr):
            delattr(_local, attr)


def _muted():
    return getattr(_local, "muted", False)


def _scaled(frac):
    lo, hi = getattr(_local, "span", (0.0, 1.0))
    frac = max(0.0, min(1.0, float(frac)))
    return lo + (hi - lo) * frac


def step(frac, msg):
    """A phase of the run: moves the progress bar and names the phase.

    Coarse by design — one per thing a user would call a step ("reading the
    NHC advisory"), not one per HTTP request. Details go to `note()`.
    """
    if _muted():
        return
    frac = _scaled(frac)
    sink = getattr(_local, "sink", None)
    if sink is not None:
        try:
            sink(frac, str(msg), "step")
        except Exception:                       # noqa: BLE001
            pass                                # narration must never fail a run
        return
    print("PROGRESS {:.3f} {}".format(frac, msg), flush=True)


def note(msg):
    """A detail under the current step — what a feed returned, which cycle got
    picked, why something was skipped. Terminal only; the bar does not move."""
    if _muted():
        return
    sink = getattr(_local, "sink", None)
    if sink is not None:
        try:
            sink(None, str(msg), "note")
        except Exception:                       # noqa: BLE001
            pass
        return
    print("     - {}".format(msg), flush=True)


def warn(msg):
    """A detail that is bad news but not fatal — a feed that came back empty, a
    read that was skipped. Same channel as `note`, marked so it reads as a
    finding rather than progress."""
    note("! " + str(msg))


__all__ = ["set_sink", "mute", "span", "reset", "step", "note", "warn"]
