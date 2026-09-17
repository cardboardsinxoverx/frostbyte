#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_memwatch.py — the GUI watches its own memory, and says WHERE it went.

2026-09-16: the launcher's own process went from 4 GB to 37 GB twice in one
afternoon and took the machine down both times, and nothing in the log said
what was allocating — the kernel's OOM line names the process, not the
code. Seven capped reproductions afterwards (bare host, offscreen, the real
display, lanes on and off, the model page, a loop, a handoff) sat at 4 GB.
A runaway that only happens on the desk needs an instrument that is on the
desk. This is it.

A daemon thread reads VmRSS every SAMPLE_S. When the number climbs faster
than JUMP_MB in a minute, or past CEILING_MB, it writes the Python stack of
every thread — the main thread first, then the busiest — to the log at
WARNING, at most once a minute. That is the line that would have named the
culprit the first time; anything a person can do to a Qt app in the seconds
before the kill is in one of those stacks.

Reading /proc costs nothing; the stacks are taken only when something is
already wrong. The watch itself changes nothing the app does.

The one thing in here that DOES change the process is pin_mmap_threshold,
which the launcher calls first thing: glibc's sliding mmap threshold is why
the GUI's resident size used to ratchet up to the busiest moment of a session
and stay there (see its docstring). When the watch alarms it also hands free
heap back with malloc_trim and logs the resident size before and after, so a
log from the desk says how much of a runaway was only malloc keeping pages.
"""

import logging
import os
import sys
import threading
import time
import traceback

log = logging.getLogger(__name__)

SAMPLE_S = 15          # how often RSS is read
WINDOW_S = 60          # the growth window the jump is judged over
JUMP_MB = 3000         # this much growth inside the window is a runaway
CEILING_MB = 12000     # ...and so is standing above this at all
QUIET_S = 60           # at most one stack dump per this many seconds
FRAMES = 10            # innermost frames kept per thread

_thread = None

# glibc mallopt() parameter number for M_MMAP_THRESHOLD (malloc.h).
M_MMAP_THRESHOLD = -3
# Allocations at least this big get their own mapping, handed back to the OS
# the moment they are freed. A frame raster is 9-32 MB and a warp grid more;
# Python objects, Qt's small allocations and numpy's small arrays stay on the
# heaps, where they are fast.
MMAP_THRESHOLD_BYTES = 4 << 20


def rss_mb(pid="self"):
    """Resident set size in MB off /proc, or 0 where /proc is not a thing."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _glibc():
    """The C library, when this process runs on glibc; None anywhere else
    (Windows' NT heap, macOS, musl), where there is nothing here to tune."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        if not os.confstr("CS_GNU_LIBC_VERSION").startswith("glibc"):
            return None
        import ctypes
        return ctypes.CDLL("libc.so.6")
    except (AttributeError, ValueError, OSError):
        return None


def pin_mmap_threshold(nbytes=MMAP_THRESHOLD_BYTES):
    """Fix glibc's mmap threshold at `nbytes`. True when it was set.

    WHY. glibc serves an allocation above its mmap threshold (128 KB to start)
    from a private mapping, and gives the mapping back on free. But freeing a
    large mapped block RAISES the threshold to that block's size, up to 32 MB.
    After the first frame a loop worker drops, every later raster, warp grid
    and QImage buffer comes out of the main heap or a thread arena instead,
    and a heap cannot shrink past anything still alive above the freed space.
    The GUI's resident size therefore climbed to the busiest moment of the
    session and stayed: Evan's launcher sat at 4.46 GB after 50 minutes with
    about 2.6 GB of it in malloc heaps. Setting the threshold explicitly also
    turns the sliding adjustment off.

    Measured (scratch churn: 32 MB grids freed, 9 MB rasters on four worker
    threads, a few small survivors, everything dropped): 190-210 MB left
    resident by default, 7 MB with the threshold at 4 MB; the round-1 probe of
    24 frames x 5 product changes went from 2073 MB to 826 MB after drain.
    The price is fresh pages for every big allocation: the churn, which does
    nothing BUT allocate, ran 10-14 s against 8-11 s; round 1's real warp work
    ran 28 s against 26-28 s.

    Left alone when MALLOC_MMAP_THRESHOLD_ is in the environment (glibc read
    it at startup: someone chose), and a no-op off glibc."""
    if os.environ.get("MALLOC_MMAP_THRESHOLD_"):
        return False
    libc = _glibc()
    if libc is None:
        return False
    try:
        return bool(libc.mallopt(M_MMAP_THRESHOLD, int(nbytes)))
    except (AttributeError, OSError, ValueError):
        return False


def trim():
    """Hand free malloc heap back to the OS. (rss_mb before, after), or None
    off glibc."""
    libc = _glibc()
    if libc is None:
        return None
    before = rss_mb()
    try:
        libc.malloc_trim(0)
    except (AttributeError, OSError):
        return None
    return before, rss_mb()


def judge(samples, ceiling_mb=CEILING_MB, jump_mb=JUMP_MB, window_s=WINDOW_S):
    """(reason, growth_mb) for a list of (t, rss_mb) samples, newest last —
    reason '' when nothing is wrong. Pure, so a test can hand it numbers."""
    if not samples:
        return "", 0
    t_now, now = samples[-1]
    base = now
    for t, r in samples:
        if t_now - t <= window_s:
            base = r
            break
    growth = now - base
    if growth >= jump_mb:
        return f"+{growth} MB in {int(t_now - samples[0][0]) or window_s}s", growth
    if now >= ceiling_mb:
        return f"{now} MB resident", growth
    return "", growth


def _busy_ticks():
    """{native tid: cpu ticks} for every thread of this process."""
    out = {}
    try:
        for t in os.listdir("/proc/self/task"):
            try:
                with open(f"/proc/self/task/{t}/stat", encoding="utf-8") as fh:
                    parts = fh.read().rsplit(")", 1)[1].split()
                out[int(t)] = int(parts[11]) + int(parts[12])
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        pass
    return out


def stacks(limit=FRAMES):
    """The Python stack of every thread, main first, then by CPU spent —
    the watcher's own thread left out."""
    frames = sys._current_frames()
    main = threading.main_thread()
    ticks = _busy_ticks()
    threads = [t for t in threading.enumerate() if t.name != "fb-memwatch"]
    threads.sort(key=lambda t: (t is not main,
                                -ticks.get(getattr(t, "native_id", 0) or 0, 0)))
    out = []
    for t in threads:
        fr = frames.get(t.ident)
        if fr is None:
            continue
        lines = traceback.format_stack(fr)[-limit:]
        out.append(f"--- {t.name} (tid {getattr(t, 'native_id', '?')}, "
                   f"{ticks.get(getattr(t, 'native_id', 0) or 0, 0)} ticks)\n"
                   + "".join(lines))
    return "\n".join(out)


def alarm_report(reason):
    """What an alarm writes: the reason, what malloc_trim gave back, and every
    thread's stack. The stacks come first, so they show the moment the alarm
    fired rather than the moment after a trim."""
    try:
        dump = stacks()
    except Exception as e:                                    # noqa: BLE001
        dump = f"(no stacks: {e})"
    try:
        trimmed = trim()
    except Exception:                                         # noqa: BLE001
        trimmed = None
    note = (f"; malloc_trim {trimmed[0]} -> {trimmed[1]} MB resident"
            if trimmed else "")
    return f"{reason}{note} — thread stacks:\n{dump}"


def _loop(sample_s, window_s):
    samples = []
    last_dump = 0.0
    while True:
        time.sleep(sample_s)
        now = time.time()
        samples.append((now, rss_mb()))
        samples = [(t, r) for t, r in samples if now - t <= window_s * 2]
        reason, _growth = judge(samples, window_s=window_s)
        if reason and now - last_dump >= QUIET_S:
            last_dump = now
            log.warning("memory watch: %s", alarm_report(reason))


def start(sample_s=SAMPLE_S, window_s=WINDOW_S):
    """Start the watch once. Safe to call twice; a no-op without /proc."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    if not rss_mb():
        return None
    _thread = threading.Thread(target=_loop, args=(sample_s, window_s),
                               name="fb-memwatch", daemon=True)
    _thread.start()
    return _thread
