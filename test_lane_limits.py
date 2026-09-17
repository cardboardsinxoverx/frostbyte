"""The resource ceilings on everything the GUI spawns.

WHY THIS FILE EXISTS.

A fresh Python that imports numpy starts an OpenBLAS pool of one thread per
core, whether or not it ever does a matrix multiply worth threading. FrostByte
renders are griddata / cartopy / network bound, so those extra threads buy
nothing and spin-wait; two products (sat.py, forecast_maps.py) had already
learned that and pinned their own fan-out workers. The GUI's dozen background
lanes had not, and each lane is independently allowed one child, so a busy app
could hold five or six renders at once with a twelve-thread BLAS pool under
every one of them -- ~70 runnable threads on twelve cores, most of them idling
loudly while the useful work waited on NOMADS.

These tests pin the fix BEHAVIOURALLY -- what a spawned child actually sees in
its environment and its scheduling priority -- rather than by reading the
source of the launchers, which moves.
"""
import os
import subprocess
import sys

import pytest

import fb_limits


# --- the env the ceilings produce -----------------------------------------

def test_child_env_pins_every_thread_var():
    env = fb_limits.child_env(base={"PATH": "/usr/bin"})
    for var in fb_limits._THREAD_VARS:
        assert env[var] == "1", f"{var} left unpinned"
    assert env["PATH"] == "/usr/bin", "the caller's own env must survive"


def test_child_env_respects_an_explicit_override():
    """A product that has already pinned itself, or a person who exported a
    value on purpose, outranks the default."""
    env = fb_limits.child_env(base={"OMP_NUM_THREADS": "4"})
    assert env["OMP_NUM_THREADS"] == "4"
    assert env["OPENBLAS_NUM_THREADS"] == "1"    # the rest still get pinned


def test_a_strict_layers_proof_run_is_not_handed_to_spawned_renders():
    """FB_STRICT_LAYERS turns a lost layer into exit 1. The GUI reads exit 1 as
    'Failed.' and never previews the chart the run wrote, so a shell that
    exported it for a proof run must not pass it to what the app spawns."""
    env = fb_limits.child_env(base={"FB_STRICT_LAYERS": "1", "PATH": "/usr/bin"})
    assert "FB_STRICT_LAYERS" not in env
    assert env["PATH"] == "/usr/bin"


def test_child_env_threads_is_tunable():
    env = fb_limits.child_env(base={}, threads=3)
    assert env["MKL_NUM_THREADS"] == "3"


def test_a_pinned_child_really_starts_one_thread():
    """The end of the chain: numpy in a child holding this env must not open a
    thread per core. This is the measurement the whole change rests on."""
    code = ("import numpy, os;"
            "a=numpy.random.rand(200,200);"
            "(a@a).sum();"
            "print(len(os.listdir('/proc/self/task')))")
    if not os.path.isdir("/proc/self/task"):
        pytest.skip("needs procfs")
    pinned = subprocess.run([sys.executable, "-c", code],
                            env=fb_limits.child_env(), capture_output=True,
                            text=True, timeout=180)
    assert pinned.returncode == 0, pinned.stderr
    assert int(pinned.stdout.strip()) == 1, (
        f"pinned child opened {pinned.stdout.strip()} threads")


# --- the lane launcher -----------------------------------------------------

@pytest.fixture
def qapp():
    pytest.importorskip("PyQt6.QtCore")
    from PyQt6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def _run_lane(qapp, code, timeout_ms=60000):
    """Start a one-liner through start_lane and return its stdout."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    fb_limits.start_lane(proc, sys.executable, ["-c", code])
    assert proc.waitForStarted(20000), "lane never started"
    assert proc.waitForFinished(timeout_ms), "lane never finished"
    return bytes(proc.readAllStandardOutput()).decode().strip()


def test_lane_child_sees_the_thread_ceiling(qapp):
    out = _run_lane(qapp, "import os;print(os.environ.get('OMP_NUM_THREADS'))")
    assert out == "1"


def test_lane_child_keeps_the_rest_of_the_environment(qapp):
    """The ceilings are ADDED to the inherited environment, not a replacement
    for it -- a lane whose child lost PATH or FROSTBYTE_OUTPUT would write its
    product into the wrong tree, or fail to find its interpreter's siblings."""
    out = _run_lane(qapp, "import os;print(bool(os.environ.get('PATH')))")
    assert out == "True"


@pytest.mark.skipif(not hasattr(os, "getpriority"), reason="POSIX only")
def test_lane_child_runs_at_background_priority(qapp):
    """A fan-out of renders must never cost the desktop its responsiveness."""
    out = _run_lane(qapp, "import os;print(os.getpriority(os.PRIO_PROCESS,0))")
    assert int(out) == fb_limits.LANE_NICE


def test_a_lane_child_does_not_inherit_strict_layers(qapp, monkeypatch):
    monkeypatch.setenv("FB_STRICT_LAYERS", "1")
    out = _run_lane(qapp, "import os;print(os.environ.get('FB_STRICT_LAYERS'))")
    assert out == "None"


def test_a_lane_can_be_told_where_to_write(qapp):
    """Some lanes have to route their child's OUTPUT, not just cap its threads.

    The GUI's ScriptRunner sets FROSTBYTE_OUTPUT so a run lands in the preview
    scratch instead of the user's real output folder; a rota spawning a raw
    QProcess had no way to say the same thing, because setting the environment
    is part of what start() does here and cannot be done afterwards. The
    forecast fan rota is the first caller — without this it files sixty-five
    charts nobody asked for into the output tree every model cycle."""
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
    fb_limits.start_lane(
        proc, sys.executable,
        ["-c", "import os;print(os.environ.get('FROSTBYTE_OUTPUT'),"
               "os.environ.get('OMP_NUM_THREADS'),bool(os.environ.get('PATH')))"],
        env={"FROSTBYTE_OUTPUT": "/tmp/fb-lane-env-test"})
    assert proc.waitForStarted(20000) and proc.waitForFinished(60000)
    out = bytes(proc.readAllStandardOutput()).decode().strip()
    # The extra env is MERGED: the ceilings and the inherited environment both
    # survive it, which is the bug a wholesale replacement would introduce.
    assert out == "/tmp/fb-lane-env-test 1 True", out


def test_start_lane_returns_the_process(qapp):
    from PyQt6.QtCore import QProcess
    proc = QProcess()
    assert fb_limits.start_lane(proc, sys.executable, ["-c", "pass"]) is proc
    proc.waitForFinished(30000)


# --- the cross-lane budget -------------------------------------------------

def test_lane_slots_is_at_least_one():
    """A budget of zero would mean nothing ever builds."""
    assert fb_limits.lane_slots() >= 1


def test_lane_slots_honours_the_override(monkeypatch):
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "7")
    assert fb_limits.lane_slots() == 7


def test_a_nonsense_override_falls_back_to_the_computed_budget(monkeypatch):
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "plenty")
    assert fb_limits.lane_slots() >= 1


def test_the_budget_counts_live_lanes_and_frees_them_again(qapp):
    """The count comes off the live processes, so a lane that ends -- however
    it ends -- gives its slot back with nothing to decrement."""
    from PyQt6.QtCore import QProcess
    before = fb_limits.lanes_running()
    proc = QProcess()
    fb_limits.start_lane(proc, sys.executable,
                         ["-c", "import time;time.sleep(30)"])
    assert proc.waitForStarted(20000)
    assert fb_limits.lanes_running() == before + 1
    proc.kill()                      # the ugly ending, not the clean one
    assert proc.waitForFinished(20000)
    assert fb_limits.lanes_running() == before, "a killed lane leaked its slot"


def test_may_start_lane_refuses_once_the_budget_is_full(qapp, monkeypatch):
    from PyQt6.QtCore import QProcess
    monkeypatch.setenv("FROSTBYTE_LANE_SLOTS", "1")
    assert fb_limits.may_start_lane()
    proc = QProcess()
    fb_limits.start_lane(proc, sys.executable,
                         ["-c", "import time;time.sleep(30)"])
    assert proc.waitForStarted(20000)
    try:
        assert not fb_limits.may_start_lane()
    finally:
        proc.kill()
        proc.waitForFinished(20000)
    assert fb_limits.may_start_lane(), "the slot never came back"


def test_the_budget_fails_open(monkeypatch):
    """A budget that fails closed stops the app building products, which is a
    worse bug than the one it guards against."""
    monkeypatch.setattr(fb_limits, "lanes_running",
                        lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    assert fb_limits.may_start_lane() is True
