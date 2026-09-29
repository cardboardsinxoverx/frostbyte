"""The boot window's bar is sized off measured stage times, not hand-picked
fractions (see fb_splash's docstring). These hold the rules that make it
honest: it only moves forward, it spends its width where past boots spent
their time, a counted wait follows its count, and a boot writes its timings
for the next one -- except a boot that never really happened."""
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

import json
import os
import time

import pytest

pytest.importorskip("PyQt6.QtWidgets")
from PyQt6.QtWidgets import QApplication

import fb_splash

# The suite's convention: one QApplication for the module, built at import.
app = QApplication.instance() or QApplication(["frostbyte-tests"])


def _ledger(tmp_path, stages=None, order=None):
    path = str(tmp_path / "boot_timings.json")
    if stages is not None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"order": order or list(stages), "stages": stages}, f)
    return fb_splash._Ledger(path)


def _boot(tmp_path, **kw):
    win = fb_splash.BootWindow()
    return fb_splash.Boot(app, win, ledger=_ledger(tmp_path, **kw))


def _frac(boot):
    return boot.win.frac()


def test_the_bar_spends_its_width_where_the_time_went(tmp_path):
    """A stage that took 8 of 10 seconds last time gets most of the bar;
    the import stages that take a blink get a blink."""
    stages = {"startup": {"mean": 0.1}, "viewer": {"mean": 0.1},
              "tab:meso": {"mean": 8.0}, "sky": {"mean": 1.8}}
    boot = _boot(tmp_path, stages=stages)
    boot.step("Loading the chart viewer…", key="viewer")
    at_viewer = _frac(boot)
    boot.step("Building Mesoanalysis…", key="tab:meso")
    at_meso = _frac(boot)
    boot.step("Draping the live sky…", key="sky")
    at_sky = _frac(boot)
    assert at_viewer < 0.03 and at_meso < 0.03, (at_viewer, at_meso)
    assert 0.75 < at_sky < 0.85, at_sky
    boot.win.close()


def test_the_bar_never_steps_backward(tmp_path):
    """The old milestones went 0.995 -> 0.99 into the world-base wait."""
    boot = _boot(tmp_path)
    seen = []
    orig = boot.win.set_frac
    boot.win.set_frac = lambda f: (seen.append(f), orig(f))
    for key in ("viewer", "maps", "setup", "tab:state", "tab:meso"):
        boot.step(key, key=key)
    boot.wait(lambda: True, 5.0, text="Opening Global Analysis…",
              key="meso_globe")                        # satisfied on arrival
    boot.wait(lambda: False, 0.3, text="Draping the live sky…", key="sky")
    assert seen == sorted(seen), seen
    boot.win.close()


def test_rewording_a_stage_is_not_a_new_stage(tmp_path):
    boot = _boot(tmp_path)
    boot.step("Fetching…", key="world_base")
    lo = _frac(boot)
    boot.step("Fetching… 3 of 18", key="world_base")
    assert _frac(boot) == lo
    assert [k for k, _s, _w in boot._runs] == ["startup"]
    boot.win.close()


def test_a_counted_wait_follows_its_count(tmp_path):
    """The world base counts its tiles; the bar tracks the count, not the
    clock, and stops short of the end of the stage's share until it lands."""
    # The sky's waiting cost is spelled out: a waiting world base plans the
    # sky at it (COLD_TOGETHER), and the default would move the share.
    stages = {"startup": {"mean": 0.0}, "world_base": {"mean": 5.0,
                                                       "active": 100.0},
              "sky": {"mean": 5.0, "active": 5.0}}
    boot = _boot(tmp_path, stages=stages)
    state = {"n": 0}

    def progress():
        state["n"] += 1
        return min(state["n"] / 10.0, 0.5)

    marks = []
    orig = boot.win.set_frac
    boot.win.set_frac = lambda f: (marks.append(f), orig(f))
    boot.wait(lambda: False, 1.2, text="Fetching the globe's world imagery…",
              key="world_base", progress=progress)
    # Active 100 s against 5 s still to come: the stage owns ~95% of the
    # bar, and half its tiles in is about half the bar -- not 99%.
    lo, hi = boot._lo, boot._hi
    assert hi - lo > 0.9, (lo, hi)
    held = max(f for f in marks if f < hi - 0.01)   # before it timed out
    assert abs((held - lo) / (hi - lo) - 0.5) < 0.02, (held, lo, hi)
    assert boot._runs[-1][0] == "world_base" and boot._runs[-1][2] is True
    boot.win.close()


_BEFORE_THE_WAITS = ("viewer", "maps", "setup", "tab:state", "tab:meso",
                     "tab:regional", "tab:satrad", "tab:specialty", "tab:rest",
                     "session", "layout", "globes")


def _through_the_quick_stages(boot):
    """Every stage before the network waits, and those waits satisfied on
    arrival -- the shape of a boot up to the world base."""
    for key in _BEFORE_THE_WAITS:
        boot.step(key, key=key)
    for key in ("sat", "nexrad", "meso_globe", "charts", "storm_globe"):
        boot.wait(lambda: True, 5.0, text=key, key=key)


def test_a_first_boot_gives_the_network_waits_the_bar(tmp_path):
    """A machine's first boot has a cold cache by definition, and on it the
    world base and the sky are ~3 of its 3.5 minutes. Planned at their usual
    cost (5 s and 8 s) they got the last third of the bar between them and
    the sky's minute sat at 99% -- 0.6.1 on a Windows-on-ARM runner,
    2026-09-29."""
    boot = _boot(tmp_path)                      # no file: the first boot
    _through_the_quick_stages(boot)
    boot.wait(lambda: False, 0.1, text="Fetching the globe's world imagery…",
              key="world_base")
    assert boot._runs[-1][0] == "world_base"
    at_sky = _frac(boot)                # the end of the base's share
    boot.wait(lambda: False, 0.1, text="Draping the live sky…", key="sky")
    sky_lo, sky_hi = boot._lo, boot._hi
    # The quick stages take seconds, so they get a small part of the bar...
    assert at_sky < 0.8, at_sky
    # ...and the sky keeps a real share of it rather than a sliver at 99%.
    assert sky_hi - sky_lo > 0.2, (sky_lo, sky_hi)
    boot.win.close()


def test_a_first_boot_is_planned_cold_from_the_start(tmp_path):
    led = _ledger(tmp_path)
    assert not led.measured
    cold = led.after("globes", {"globes"})
    warm = sum(led.mean.get(k, 0.0)
               for k in led.order[led.order.index("globes") + 1:])
    assert cold - warm > 150, (cold, warm)


def test_a_boot_that_waits_for_the_base_saves_room_for_the_sky(tmp_path):
    """On a measured machine that usually relaunches warm, both long waits
    have a typical cost near zero. A boot that has to fetch the base will
    fetch the sky too (one two-hour horizon), so the sky is planned at its
    waiting cost the moment the base is found waiting."""
    stages = {"startup": {"mean": 0.0},
              "sat": {"mean": 3.0, "active": 3.0},
              "world_base": {"mean": 2.0, "active": 130.0},
              "sky": {"mean": 1.0, "active": 50.0}}
    boot = _boot(tmp_path, stages=stages)
    boot.wait(lambda: False, 0.1, text="Fetching the globe's world imagery…",
              key="world_base")
    base_hi = _frac(boot)               # the end of the base's share
    boot.wait(lambda: False, 0.1, text="Draping the live sky…", key="sky")
    assert boot._hi - boot._lo > 0.2, (boot._lo, boot._hi)
    assert base_hi < 0.8, base_hi
    boot.win.close()


def test_a_warm_relaunch_plans_the_long_waits_at_their_usual_cost(tmp_path):
    """The satellite first frame waits a few seconds on EVERY boot, warm or
    cold, so it says nothing about the cache: while it waits, the base and
    the sky stay planned at their typical cost."""
    stages = {"startup": {"mean": 0.0},
              "sat": {"mean": 3.0, "active": 3.0},
              "world_base": {"mean": 2.0, "active": 130.0},
              "sky": {"mean": 1.0, "active": 50.0}}
    led = _ledger(tmp_path, stages=stages)
    assert led.measured
    assert led.after("sat", {"startup", "sat"}, waiting=True) == 3.0


def test_a_clock_driven_wait_moves_but_never_arrives(tmp_path):
    stages = {"startup": {"mean": 0.0}, "sat": {"mean": 1.0, "active": 1.0},
              "sky": {"mean": 1.0}}
    boot = _boot(tmp_path, stages=stages)
    marks = []
    orig = boot.win.set_frac
    boot.win.set_frac = lambda f: (marks.append(f), orig(f))
    t0 = time.monotonic()
    boot.wait(lambda: time.monotonic() - t0 > 0.6, 3.0,
              text="Fetching live satellite imagery…", key="sat")
    inside = [f for f in marks[:-1] if f > 0]
    assert len(inside) > 3, "the bar did not move during the wait"
    assert max(inside) < boot._hi
    boot.win.close()


def test_finish_writes_the_timings_the_next_boot_reads(tmp_path):
    boot = _boot(tmp_path)
    boot.step("Building Mesoanalysis…", key="tab:meso")
    time.sleep(0.05)
    boot.step("Building Satellite & Radar…", key="tab:satrad")
    boot.finish()
    path = str(tmp_path / "boot_timings.json")
    data = json.load(open(path, encoding="utf-8"))
    assert data["order"] == ["startup", "tab:meso", "tab:satrad"]
    # The first boot replaces the defaults outright rather than blending
    # with them: the defaults are a guess, this is a measurement.
    assert 0.04 < data["stages"]["tab:meso"]["mean"] < 1.0
    nxt = fb_splash._Ledger(path)
    assert nxt.measured and nxt.order == data["order"]
    assert nxt.expected("tab:meso") == data["stages"]["tab:meso"]["mean"]


def test_a_boot_that_never_ran_writes_nothing(tmp_path):
    """test_memwatch drives finish() on a bare Boot; that must not overwrite
    a real machine's history with a zero-second boot."""
    _boot(tmp_path).finish()
    assert not os.path.exists(str(tmp_path / "boot_timings.json"))


def test_a_broken_ledger_is_the_defaults(tmp_path):
    path = tmp_path / "boot_timings.json"
    path.write_text("{not json")
    led = fb_splash._Ledger(str(path))
    assert not led.measured
    assert led.order == [k for k, _m, _a in fb_splash.DEFAULT_SECONDS]


def test_the_percent_never_claims_done_early(tmp_path):
    win = fb_splash.BootWindow()
    win.set_frac(0.999)
    assert win._percent.text() == "99%"
    win.set_frac(1.0)
    assert win._percent.text() == "100%"
    win.close()
