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
WARNING. That is the line that would have named the culprit the first time;
anything a person can do to a Qt app in the seconds before the kill is in one
of those stacks.

ONE DUMP PER CLIMB, NOT PER MINUTE. The ceiling is a standing condition, and it
used to re-dump every QUIET_S for as long as it stood: a session parked at
13 GB wrote ~4,700 lines of near-identical stacks a minute, ~100 MB a day, and
the dump that mattered was buried in hundreds that did not. Now a high that
holds dumps once; it dumps again only after another REDUMP_MB of growth, and
otherwise says it is still there in one line every NOTE_S.

NOT THE BOOT. The launcher's normal start allocates ~3 GB inside a minute,
which is exactly the jump rule, so every launch used to book a full dump of
nothing wrong. The jump rule waits until the boot window closes (fb_splash
calls arm()) or GRACE_S passes; the ceiling counts from the first sample.

Reading /proc costs nothing; the stacks are taken only when something is
already wrong. Nothing here changes what the app does, except:

The launcher calls pin_mmap_threshold first thing: glibc's sliding mmap
threshold is why the GUI's resident size used to ratchet up to the busiest
moment of a session and stay there. When the watch dumps it also hands free
heap back with malloc_trim and logs the resident size before and after.


WINDOWS. /proc is Linux, and the .exe is the build Evan cannot run himself, so
the watch must not quietly vanish there. Without /proc the resident size and
the per-thread CPU come from psutil (already a dependency); /proc stays the
fast path where it exists. A platform with neither says so once in the log.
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
REDUMP_MB = JUMP_MB // 4   # a high that holds dumps again only after this growth
NOTE_S = 15 * 60       # ...and otherwise says it is still there this often
GRACE_S = 300          # the jump rule waits for arm() or this long after start
FRAMES = 10            # innermost frames kept per thread

_thread = None
_armed = threading.Event()
_stop = threading.Event()


def arm():
    """The boot is over: from here on a fast climb is a runaway, not the app
    loading itself. fb_splash calls this when the boot window closes."""
    _armed.set()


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


# glibc mallopt() parameter number for M_MMAP_THRESHOLD (malloc.h).
M_MMAP_THRESHOLD = -3
# Allocations at least this big get their own mapping, handed back to the OS
# the moment they are freed. A frame raster is 9-32 MB and a warp grid more;
# Python objects, Qt's small allocations and numpy's small arrays stay on the
# heaps, where they are fast.
MMAP_THRESHOLD_BYTES = 4 << 20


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
    Setting the threshold explicitly also turns the sliding adjustment off.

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


class _DumpGate:
    """Decides when a reason to dump becomes a dump. See the module docstring.

    An EPISODE is a run of samples that all have a reason. Its first sample
    dumps (at most one dump per QUIET_S across episodes). Inside it, another
    dump needs REDUMP_MB more resident memory than the last one showed; short
    of that, one line every NOTE_S says the high is still standing."""

    def __init__(self):
        self.in_episode = False
        self.last_dump_t = None
        self.last_dump_rss = 0
        self.last_note_t = None

    def decide(self, reason, rss, now):
        """'dump', 'note' or None."""
        if not reason:
            self.in_episode = False
            return None
        quiet = self.last_dump_t is not None and now - self.last_dump_t < QUIET_S
        if not self.in_episode:
            if quiet:
                return None
            self.in_episode = True
            return self._dump(rss, now)
        if rss - self.last_dump_rss >= REDUMP_MB and not quiet:
            return self._dump(rss, now)
        if now - self.last_note_t >= NOTE_S:
            self.last_note_t = now
            return "note"
        return None

    def _dump(self, rss, now):
        self.last_dump_t = self.last_note_t = now
        self.last_dump_rss = rss
        return "dump"


def alarm_report(reason):
    """What an alarm writes: the reason, what malloc_trim gave back, and every
    thread's stack. Trim runs after the stacks so the log can say how much of
    a runaway was only malloc keeping pages."""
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


def _loop(sample_s, window_s, grace_s=GRACE_S, clock=None, sleep=None,
          sample=None):
    """The watch. `clock`, `sleep` and `sample` default to the real time and
    rss_mb(); a test hands in its own so an hour passes in a moment."""
    clock = clock or time.time
    sleep = sleep or time.sleep
    started = clock()
    booting = True
    samples = []
    gate = _DumpGate()
    while not _stop.is_set():
        sleep(sample_s)
        if _stop.is_set():
            break
        now = clock()
        rss = (sample or rss_mb)()
        if booting and (_armed.is_set() or now - started >= grace_s):
            booting = False
            samples = []        # the boot's own climb is no baseline for a jump
        samples.append((now, rss))
        samples = [(t, r) for t, r in samples if now - t <= window_s * 2]
        if booting:
            reason = f"{rss} MB resident" if rss >= CEILING_MB else ""
        else:
            reason, _growth = judge(samples, window_s=window_s)
        action = gate.decide(reason, rss, now)
        if action == "dump":
            log.warning("memory watch: %s", alarm_report(reason))
            _cap_app_log()
        elif action == "note":
            log.warning("memory watch: %s — still standing; the stacks were "
                        "last written %s, at %d MB", reason,
                        time.strftime("%H:%M", time.localtime(gate.last_dump_t)),
                        gate.last_dump_rss)


def _cap_app_log():
    """A dump is the biggest single thing written to the app log; keep that
    log inside its size cap right after one (see fb_watchdog.cap_log)."""
    wd = sys.modules.get("fb_watchdog")
    if wd is not None:
        try:
            wd.cap_log()
        except Exception:                                     # noqa: BLE001
            pass


def start(sample_s=SAMPLE_S, window_s=WINDOW_S, grace_s=GRACE_S):
    """Start the watch once. Safe to call twice. A no-op, said once in the log,
    where this process's memory cannot be read at all."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return _thread
    _stop.clear()
    if not rss_mb():
        log.warning("memory watch: this process's memory cannot be read here "
                    "(no /proc, no psutil) -- the watch is off")
        return None
    if not _rss_proc():
        log.info("memory watch: no /proc here; reading memory through psutil")
    _thread = threading.Thread(target=_loop, args=(sample_s, window_s, grace_s),
                               name="fb-memwatch", daemon=True)
    _thread.start()
    return _thread


def stop(timeout=2.0):
    """End the watch and wait for its thread. The app never calls this (the
    thread is a daemon and dies with the process); a test that started the
    watch at 100 Hz does, so the loop does not run on under every test after
    it, reading /proc and judging samples beside whatever they open."""
    global _thread
    _stop.set()
    t = _thread
    if t is not None and t.is_alive() and t is not threading.current_thread():
        t.join(timeout)
    _thread = None
    ended = t is None or not t.is_alive()
    if ended:
        _stop.clear()          # the next start() or a direct _loop() runs
    return ended
