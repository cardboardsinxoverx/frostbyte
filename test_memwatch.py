"""fb_memwatch: the GUI's own memory watch.

The thing this pins is the judgement and the dump, because the day it is
needed nobody will be there to run a profiler: 2026-09-16 the launcher ate
37 GB twice with nothing in the log to say why.
"""
import logging
import threading
import time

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
    import pytest
    pytest.importorskip("psutil")
    _hide_proc(monkeypatch)
    assert M.rss_mb() > 0


def test_without_proc_the_dump_still_ranks_threads_by_cpu(monkeypatch):
    import pytest
    pytest.importorskip("psutil")
    _hide_proc(monkeypatch)
    ticks = M._busy_ticks()
    assert threading.main_thread().native_id in ticks
