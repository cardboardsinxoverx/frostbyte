"""fb_memwatch: the GUI's own memory watch.

The thing this pins is the judgement and the dump, because the day it is
needed nobody will be there to run a profiler: 2026-09-16 the launcher ate
37 GB twice with nothing in the log to say why.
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
import subprocess
import sys
import threading
import time

import pytest

import fb_memwatch as M


def test_a_jump_inside_the_window_is_a_runaway_and_a_slow_climb_is_not():
    t0 = 1000.0
    calm = [(t0 + i * 15, 4000 + i * 10) for i in range(5)]
    assert M.judge(calm) == ("", 40)
    jump = [(t0, 4000), (t0 + 15, 5000), (t0 + 30, 6500), (t0 + 45, 7600)]
    reason, growth = M.judge(jump)
    assert growth == 3600 and reason.startswith("+3600 MB")
    # the ceiling counts on its own, growth or not
    high = [(t0, 12500), (t0 + 15, 12500)]
    assert M.judge(high)[0] == "12500 MB resident"
    assert M.judge([]) == ("", 0)


def test_the_dump_names_every_thread_main_first(caplog):
    gate = threading.Event()
    stop = threading.Event()

    def worker():
        gate.set()
        stop.wait(5)
    t = threading.Thread(target=worker, name="fb-test-worker", daemon=True)
    t.start()
    gate.wait(2)
    try:
        dump = M.stacks()
    finally:
        stop.set()
    assert dump.startswith("--- MainThread")
    assert "fb-test-worker" in dump and "stop.wait(5)" in dump
    assert "fb-memwatch" not in dump


@pytest.fixture
def stopped_watch():
    """start() here runs the watch at 100 Hz; without this it ran on, as a
    daemon, under every test after it in the process."""
    yield
    assert M.stop(), "the watch thread did not end"


def test_start_is_idempotent_and_the_loop_logs_a_runaway(monkeypatch, caplog,
                                                          stopped_watch):
    seq = iter([4000, 4000, 9000, 9000, 9000])
    monkeypatch.setattr(M, "rss_mb", lambda pid="self": next(seq, 9000))
    monkeypatch.setattr(M, "QUIET_S", 0.0)
    caplog.set_level(logging.WARNING, logger="fb_memwatch")
    a = M.start(sample_s=0.01, window_s=60, grace_s=0)
    b = M.start(sample_s=0.01, window_s=60, grace_s=0)
    assert a is b and a.is_alive()
    for _ in range(200):
        if any("memory watch" in r.message for r in caplog.records):
            break
        time.sleep(0.01)
    hits = [r for r in caplog.records if "memory watch" in r.message]
    assert hits, "a 5 GB jump went unsaid"
    assert "+5000 MB" in hits[0].message and "--- MainThread" in hits[0].message


class _Done(Exception):
    pass


def _drive(monkeypatch, series, grace_s=0, armed=False):
    """Run the watch loop over `series` (one RSS reading per 15 s sample) on a
    fake clock, and return (dumps, notes) it logged."""
    clock = {"t": 1_000_000.0}
    readings = iter(series)

    def sleep(s):
        clock["t"] += s

    def sample():
        try:
            return next(readings)
        except StopIteration:
            raise _Done from None

    armed_event = threading.Event()
    if armed:
        armed_event.set()
    monkeypatch.setattr(M, "_armed", armed_event)
    monkeypatch.setattr(M, "trim", lambda: None)
    logged = []

    class _Grab(logging.Handler):
        def emit(self, record):
            if record.threadName == threading.current_thread().name:
                logged.append(record.getMessage())

    grab = _Grab(level=logging.WARNING)
    M.log.addHandler(grab)
    try:
        M._loop(15, 60, grace_s=grace_s, clock=lambda: clock["t"], sleep=sleep,
                sample=sample)
    except _Done:
        pass
    finally:
        M.log.removeHandler(grab)
    dumps = [m for m in logged if "thread stacks:" in m]
    notes = [m for m in logged if "still standing" in m]
    return dumps, notes


def test_a_standing_high_dumps_once_and_then_only_says_so(monkeypatch):
    """13 GB for an hour used to write sixty full dumps."""
    dumps, notes = _drive(monkeypatch, [13000] * 240)
    assert len(dumps) == 1, len(dumps)
    assert len(notes) == 3, notes          # one line every fifteen minutes
    assert "13000 MB resident" in notes[0]


def test_a_high_that_keeps_climbing_dumps_again(monkeypatch):
    series = [13000] * 8 + [13400] * 4 + [13800] * 8 + [16000] * 4
    dumps, _notes = _drive(monkeypatch, series)
    assert [d.split(" — ")[0].split(";")[0] for d in dumps] == [
        "memory watch: 13000 MB resident",
        "memory watch: 13800 MB resident",
        "memory watch: 16000 MB resident"]


def test_the_boot_climb_is_not_a_runaway(monkeypatch):
    """Every launch allocates ~3 GB inside a minute while the boot window is
    up. That booked a full dump of nothing wrong on every start."""
    boot = [4000, 5000, 6500, 7600] + [7600] * 12
    assert _drive(monkeypatch, boot, grace_s=300) == ([], [])
    # ...but once the boot is over, the same climb is exactly what to catch.
    dumps, _ = _drive(monkeypatch, boot, grace_s=300, armed=True)
    assert len(dumps) == 1 and dumps[0].startswith("memory watch: +3600 MB")


def test_the_ceiling_counts_during_the_boot(monkeypatch):
    dumps, _ = _drive(monkeypatch, [4000, 9000, 12500, 12500], grace_s=300)
    assert len(dumps) == 1 and "12500 MB resident" in dumps[0]


def test_the_boot_window_arms_the_watch(monkeypatch):
    import sys
    pytest.importorskip("PyQt6.QtWidgets")
    import fb_splash
    armed = threading.Event()
    monkeypatch.setattr(M, "_armed", armed)
    monkeypatch.setitem(sys.modules, "fb_memwatch", M)

    class _Win:
        def set_stage(self, *a):
            pass

        def set_frac(self, *a):
            pass

        def close(self):
            pass

        def deleteLater(self):
            pass

    class _App:
        def processEvents(self, *a):
            pass

    fb_splash.Boot(_App(), _Win()).finish()
    assert armed.is_set()


def _hide_proc(monkeypatch):
    """Make this process look like Windows to the watch: no /proc at all."""
    import builtins
    import os
    real_open, real_listdir = builtins.open, os.listdir

    def no_proc_open(path, *a, **k):
        if str(path).startswith("/proc"):
            raise FileNotFoundError(path)
        return real_open(path, *a, **k)

    class _OsWithoutProc:
        """os, as fb_memwatch sees it -- psutil keeps the real one."""
        def __getattr__(self, name):
            return getattr(os, name)

        @staticmethod
        def listdir(path="."):
            if str(path).startswith("/proc"):
                raise FileNotFoundError(path)
            return real_listdir(path)

    monkeypatch.setattr(M, "open", no_proc_open, raising=False)
    monkeypatch.setattr(M, "os", _OsWithoutProc())


def test_without_proc_the_watch_still_reads_memory(monkeypatch):
    """The .exe has no /proc. rss_mb() returned 0 there, start() took that as
    'nothing to watch', and the build Evan cannot run had no memory watch."""
    pytest.importorskip("psutil")
    _hide_proc(monkeypatch)
    assert M.rss_mb() > 0


def test_without_proc_the_dump_still_ranks_threads_by_cpu(monkeypatch):
    pytest.importorskip("psutil")
    _hide_proc(monkeypatch)
    ticks = M._busy_ticks()
    assert threading.main_thread().native_id in ticks


# --- the mmap threshold -------------------------------------------------------
CHURN = """
import gc, sys, threading
from concurrent.futures import ThreadPoolExecutor
import numpy as np
sys.path.insert(0, {here!r})
import fb_memwatch as M
pinned = M.pin_mmap_threshold() if {pin} else False
base = M.rss_mb()
survivors, lock = [], threading.Lock()

def frame(i):
    grid = np.random.random((2000, 2000))     # a 32 MB warp grid, freed
    del grid
    rasters = [np.random.random((1100, 1100)) for _ in range(3)]  # 9 MB frames
    keep = [bytearray(256) for _ in range(50)]
    with lock:
        survivors.append(keep[-1])            # something small outlives them
    del rasters, keep

for _ in range({rounds}):
    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(frame, range(8)))
gc.collect()
print("RESULT", pinned, M.rss_mb() - base)
"""


def _retained(pin, rounds=15):
    here = _fb_sources.ROOT
    env = {k: v for k, v in os.environ.items() if k != "MALLOC_MMAP_THRESHOLD_"}
    r = subprocess.run([sys.executable, "-c",
                        CHURN.format(here=here, pin=pin, rounds=rounds)],
                       capture_output=True, text=True, timeout=300, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    _tag, pinned, mb = r.stdout.strip().splitlines()[-1].split()
    return pinned == "True", int(mb)


def test_a_pinned_threshold_hands_freed_rasters_back():
    """The ratchet, in miniature: freed 32 MB grids push glibc's threshold up,
    the 9 MB frames after them land on thread heaps, and a few small survivors
    keep those heaps from shrinking. With the threshold pinned, the frames
    are mappings and go back when freed."""
    if M._glibc() is None:
        pytest.skip("glibc only")
    _p, default_mb = _retained(pin=False)
    if default_mb < 60:
        pytest.skip(f"this glibc kept only {default_mb} MB; nothing to show")
    pinned, pinned_mb = _retained(pin=True)
    assert pinned, "pin_mmap_threshold did not take on glibc"
    assert pinned_mb < default_mb / 2, (default_mb, pinned_mb)


def test_off_glibc_nothing_is_tuned(monkeypatch):
    monkeypatch.setattr(M.sys, "platform", "win32")
    assert M._glibc() is None
    assert M.pin_mmap_threshold() is False
    assert M.trim() is None


def test_a_threshold_chosen_in_the_environment_is_left_alone(monkeypatch):
    monkeypatch.setenv("MALLOC_MMAP_THRESHOLD_", "1048576")
    assert M.pin_mmap_threshold() is False


def test_an_alarm_says_what_malloc_trim_gave_back(monkeypatch):
    monkeypatch.setattr(M, "trim", lambda: (9000, 7100))
    got = M.alarm_report("+5000 MB in 60s")
    assert got.startswith("+5000 MB in 60s; malloc_trim 9000 -> 7100 MB")
    assert "--- MainThread" in got
    monkeypatch.setattr(M, "trim", lambda: None)          # off glibc
    assert M.alarm_report("x").startswith("x — thread stacks:")


def test_the_launcher_pins_the_threshold_before_its_boot_window():
    here = _fb_sources.ROOT
    src = open(os.path.join(here, "frostbyte_gui.py"), encoding="utf-8").read()
    assert "_fb_memwatch.pin_mmap_threshold()" in src
    assert src.index("_fb_memwatch.pin_mmap_threshold()") \
        < src.index("_BOOT = fb_splash.begin(sys.argv)")
