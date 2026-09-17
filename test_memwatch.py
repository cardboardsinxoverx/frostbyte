"""fb_memwatch: the GUI's own memory watch.

The thing this pins is the judgement and the dump, because the day it is
needed nobody will be there to run a profiler: 2026-09-16 the launcher ate
37 GB twice with nothing in the log to say why.
"""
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


def test_start_is_idempotent_and_the_loop_logs_a_runaway(monkeypatch, caplog):
    seq = iter([4000, 4000, 9000, 9000, 9000])
    monkeypatch.setattr(M, "rss_mb", lambda pid="self": next(seq, 9000))
    monkeypatch.setattr(M, "QUIET_S", 0.0)
    caplog.set_level(logging.WARNING, logger="fb_memwatch")
    a = M.start(sample_s=0.01, window_s=60)
    b = M.start(sample_s=0.01, window_s=60)
    assert a is b and a.is_alive()
    for _ in range(200):
        if any("memory watch" in r.message for r in caplog.records):
            break
        time.sleep(0.01)
    hits = [r for r in caplog.records if "memory watch" in r.message]
    assert hits, "a 5 GB jump went unsaid"
    assert "+5000 MB" in hits[0].message and "--- MainThread" in hits[0].message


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
    here = os.path.dirname(os.path.abspath(__file__))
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
    here = os.path.dirname(os.path.abspath(__file__))
    src = open(os.path.join(here, "frostbyte_gui.py"), encoding="utf-8").read()
    assert "_fb_memwatch.pin_mmap_threshold()" in src
    assert src.index("_fb_memwatch.pin_mmap_threshold()") \
        < src.index("_BOOT = fb_splash.begin(sys.argv)")
