"""The fork pool that renders a range's frames: sized by memory, and never outlives its parent.

weather_maps.render_hours forks up to six frame workers. Two gaps, both on
the fan rota's lane, which the cross-lane budget counts as ONE render:

* frame_workers sized the pool by cores alone. The 2026-09-16 soak watched
  one lane add 2.4-3.8 GB in a burst (six workers at 0.7-0.9 GB each), the
  whole session's peak; on a 16 GB machine that invites OOM kills.
* Killing a lane (the model page re-aiming the rota, the watchdog, closing
  the app) SIGKILLs the engine only. Its forked workers were reparented to
  init and kept rendering outside every budget until their frame was done.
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
import os
import signal
import subprocess
import sys
import textwrap
import time

import pytest


@pytest.fixture
def plenty_of_cores(monkeypatch):
    import multiprocessing
    monkeypatch.setattr(multiprocessing, "cpu_count", lambda: 12)
    monkeypatch.delenv("FROSTBYTE_FRAME_WORKERS", raising=False)


@pytest.mark.skipif("fork" not in __import__("multiprocessing").get_all_start_methods(),
                    reason="the pool only exists where fork does")
def test_workers_are_bounded_by_available_memory(plenty_of_cores, monkeypatch):
    import weather_maps as wm
    monkeypatch.setattr(wm, "_available_mb", lambda: 64000.0)
    assert wm.frame_workers(12) == 6, "a roomy machine keeps the core-sized pool"
    monkeypatch.setattr(wm, "_available_mb",
                        lambda: wm.FRAME_RESERVE_MB + 2.5 * wm.FRAME_WORKER_MB)
    assert wm.frame_workers(12) == 2
    monkeypatch.setattr(wm, "_available_mb", lambda: 1200.0)
    assert wm.frame_workers(12) == 1, "no room for a second worker: sequential"
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "6")
    assert wm.frame_workers(12) == 1, "the override is a ceiling, not a licence to OOM"
    monkeypatch.setattr(wm, "_available_mb", lambda: None)
    assert wm.frame_workers(12) == 6, "no reading: the old sizing"


def test_the_override_never_asks_for_fork_where_there_is_none(plenty_of_cores, monkeypatch):
    """Windows has no fork. FROSTBYTE_FRAME_WORKERS was returned before the
    fork check, so a set override would send render_hours to
    mp.get_context('fork') and fail every frame after the first."""
    import multiprocessing
    import weather_maps as wm
    monkeypatch.setattr(multiprocessing, "get_all_start_methods", lambda: ["spawn"])
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "4")
    assert wm.frame_workers(12) == 1


@pytest.mark.skipif("fork" not in __import__("multiprocessing").get_all_start_methods(),
                    reason="the pool only exists where fork does")
def test_the_pool_still_renders_every_frame(tmp_path, monkeypatch):
    """The parent-death guard rides the pool's initializer; a healthy run
    must come back whole, in hour order, with the workers gone after."""
    import weather_maps as wm
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "3")
    monkeypatch.setattr(wm, "_available_mb", lambda: 64000.0)
    state = {}

    def set_hour(h):
        state["h"] = h

    def dispatch():
        with open(os.path.join(wm.OUTPUT_DIR, f"f{state['h']:03d}.png"), "wb") as fh:
            fh.write(b"png")

    made = wm.render_hours([0, 3, 6, 9, 12], set_hour, dispatch,
                           lambda i: str(tmp_path / f".stage-{i:03d}"))
    assert {i: names for i, names in made.items()} == {
        0: ["f000.png"], 1: ["f003.png"], 2: ["f006.png"], 3: ["f009.png"], 4: ["f012.png"]}


_ORPHAN_SCRIPT = textwrap.dedent("""
    import os, sys, time
    sys.path.insert(0, {root!r})
    os.environ["FROSTBYTE_FRAME_WORKERS"] = "3"
    import weather_maps as wm
    wm._available_mb = lambda: 64000.0
    pids = {pids!r}
    state = {{}}

    def set_hour(h):
        state["h"] = h

    def dispatch():
        if state["h"] == 0:
            open(os.path.join(wm.OUTPUT_DIR, "f000.png"), "wb").write(b"png")
            return
        with open(os.path.join(pids, str(os.getpid())), "w") as fh:
            fh.write(str(state["h"]))
        time.sleep(90)          # a long frame: still rendering when the lane dies

    out = {out!r}
    wm.render_hours([0, 3, 6, 9], set_hour, dispatch,
                    lambda i: os.path.join(out, ".stage-%03d" % i))
""")


def _alive(pid):
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


@pytest.mark.skipif(not sys.platform.startswith("linux"),
                    reason="reads /proc; the pool is fork-only anyway")
def test_killing_the_engine_takes_its_frame_workers_with_it(tmp_path):
    pids = tmp_path / "pids"
    pids.mkdir()
    script = tmp_path / "engine.py"
    root = _fb_sources.ROOT
    script.write_text(_ORPHAN_SCRIPT.format(root=root, pids=str(pids),
                                            out=str(tmp_path / "out")))
    env = dict(os.environ, FROSTBYTE_OUTPUT=str(tmp_path / "output"),
               QT_QPA_PLATFORM="offscreen")
    engine = subprocess.Popen([sys.executable, str(script)], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    workers = []
    try:
        deadline = time.time() + 120
        while time.time() < deadline and len(os.listdir(pids)) < 3:
            if engine.poll() is not None:
                pytest.fail(f"engine exited early ({engine.returncode})")
            time.sleep(0.2)
        workers = [int(p) for p in os.listdir(pids)]
        assert len(workers) == 3, "the pool never started three workers"
        engine.send_signal(signal.SIGKILL)      # what QProcess.kill() does
        engine.wait(timeout=10)
        deadline = time.time() + 8
        while time.time() < deadline and any(_alive(p) for p in workers):
            time.sleep(0.1)
        left = [p for p in workers if _alive(p)]
        assert not left, f"frame workers {left} outlived the engine that forked them"
    finally:
        if engine.poll() is None:
            engine.kill()
        for p in workers:                       # our own grandchildren only
            if _alive(p):
                try:
                    os.kill(p, signal.SIGKILL)
                except OSError:
                    pass
