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
already wrong. Nothing here changes what the app does.

WINDOWS. /proc is Linux, and the .exe is the build Evan cannot run himself, so
the watch must not quietly vanish there. Without /proc the resident size and
the per-thread CPU come from psutil (already a dependency); /proc stays the
fast path where it exists. A platform with neither says so once in the log.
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


def _rss_proc(pid="self"):
    """VmRSS in MB off /proc, or 0 where /proc is not a thing."""
    try:
        with open(f"/proc/{pid}/status", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def _rss_psutil(pid="self"):
    """The same number through psutil, for Windows and anything else with no
    /proc. 0 if psutil is missing or the process cannot be read."""
    try:
        import psutil
        proc = psutil.Process(None if pid == "self" else int(pid))
        return int(proc.memory_info().rss) // 2 ** 20
    except Exception:                                         # noqa: BLE001
        return 0


def rss_mb(pid="self"):
    """Resident set size in MB: /proc where it exists, psutil elsewhere, 0 when
    neither can say."""
    return _rss_proc(pid) or _rss_psutil(pid)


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
    """{native tid: cpu ticks} for every thread of this process. psutil's
    per-thread seconds, in hundredths, where there is no /proc."""
    out = {}
    try:
        for t in os.listdir("/proc/self/task"):
            try:
                with open(f"/proc/self/task/{t}/stat", encoding="utf-8") as fh:
                    parts = fh.read().rsplit(")", 1)[1].split()
                out[int(t)] = int(parts[11]) + int(parts[12])
            except (OSError, ValueError, IndexError):
                continue
        return out
    except OSError:
        pass
    try:
        import psutil
        for th in psutil.Process().threads():
            out[int(th.id)] = int(round((th.user_time + th.system_time) * 100))
    except Exception:                                         # noqa: BLE001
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
            try:
                dump = stacks()
            except Exception as e:                            # noqa: BLE001
                dump = f"(no stacks: {e})"
            log.warning("memory watch: %s — thread stacks:\n%s", reason, dump)


def start(sample_s=SAMPLE_S, window_s=WINDOW_S):
    """Start the watch once. Safe to call twice. A no-op, said once in the log,
    where this process's memory cannot be read at all."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    if not rss_mb():
        log.warning("memory watch: this process's memory cannot be read here "
                    "(no /proc, no psutil) -- the watch is off")
        return None
    if not _rss_proc():
        log.info("memory watch: no /proc here; reading memory through psutil")
    _thread = threading.Thread(target=_loop, args=(sample_s, window_s),
                               name="fb-memwatch", daemon=True)
    _thread.start()
    return _thread
