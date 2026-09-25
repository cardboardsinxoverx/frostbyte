"""Switching models pauses the piece in flight and starts the one on screen.

A kill threw away a window UCAR was already cutting. The piece is SIGSTOP'd
instead, dropped off the lane count, and SIGCONT'd when that model is on
screen again or when the model on screen has nothing left to build.

No launcher and no real process: os.kill is recorded, and the stand-in
process only has to answer processId().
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                       # noqa: E402

W = G.WeatherLauncherApp


def _spec(key, label, model):
    return {"key": key, "label": label, "model": model,
            "frames": 4, "hours": [0, 3, 6, 9], "step": 3, "fps": 8,
            "lead": 9, "command": ["py", "forecast_maps.py", "mslp",
                                   "--model", model, "--fhr", "0-9/3"],
            "fan_hours": [0, 3, 6, 9],
            "fan_command": ["py", "forecast_maps.py", "mslp",
                            "--model", model, "--fhr", "0-36/3"],
            "fan_label": label}


class Proc:
    def __init__(self, pid):
        self.pid = pid
        self.killed = False

    def processId(self):
        return self.pid

    def kill(self):
        self.killed = True

    def deleteLater(self):
        pass


class Owner:
    _fan_aim = W._fan_aim
    _fan_tick = W._fan_tick

    def __init__(self):
        self.fan_prebuild_enabled = True
        self.fcst_rng = object()
        self._runners = set()
        self.model_browser = None
        self.built = []
        self._fan_parked = {}
        self._fan_later = []
        self.current = _spec("gfs", "GFS MSLP", "GFS")

    def _fcst_anim_spec(self, **_kw):
        return dict(self.current), ""

    def _fan_next_piece(self, spec):
        if getattr(self, "whole", False):
            return None
        piece = dict(spec)
        piece["hours"] = [0, 3]
        piece["frames"] = 2
        return piece

    def _fan_lookup(self, key):
        return {"hours": {}, "skip": set()}

    def _fan_build(self, spec):
        proc = Proc(1000 + len(self.built))
        self._fan_proc = proc
        self._fan_spec = spec
        self.built.append(spec)


def _kills(monkeypatch):
    sent = []

    def kill(pid, sig):
        sent.append((pid, sig))

    monkeypatch.setattr(G.os, "kill", kill)
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: True)
    # The stand-in pids are small numbers that belong to real processes on
    # this machine; the walk under them is not part of these tests.
    monkeypatch.setattr(G, "_fan_tree", lambda pid: [pid])
    return sent


def test_switching_models_pauses_the_old_one_and_starts_the_new(monkeypatch):
    sent = _kills(monkeypatch)
    o = Owner()
    running = Proc(42)
    o._fan_proc = running
    o._fan_spec = _spec("gfs", "GFS MSLP", "GFS")
    o.current = _spec("nam", "NAM MSLP", "NAM")
    o._fan_aim()
    assert (42, signal.SIGSTOP) in sent
    assert not running.killed
    assert o._fan_parked["gfs"]["proc"] is running
    assert len(o.built) == 1 and o.built[0]["key"] == "nam"
    assert o._fan_proc is not running


def test_switching_back_resumes_instead_of_starting_over(monkeypatch):
    sent = _kills(monkeypatch)
    o = Owner()
    running = Proc(42)
    o._fan_proc = running
    o._fan_spec = _spec("gfs", "GFS MSLP", "GFS")
    o._fan_out = ["cutting the NAM window"]
    o.current = _spec("nam", "NAM MSLP", "NAM")
    o._fan_aim()                       # pauses GFS, starts NAM
    assert len(o.built) == 1
    nam = o._fan_proc
    o.current = _spec("gfs", "GFS MSLP", "GFS")
    o._fan_aim()                       # pause NAM (no pid on the stand-in build)
    # The NAM stand-in from _fan_build has a pid, so it pauses too, then GFS
    # is continued.
    assert (42, signal.SIGCONT) in sent
    assert o._fan_proc is running
    assert o._fan_out == ["cutting the NAM window"]
    assert nam is not o._fan_proc
    assert not running.killed


def test_a_process_with_no_pid_is_still_killed(monkeypatch):
    _kills(monkeypatch)
    o = Owner()
    running = Proc(0)
    o._fan_proc = running
    o._fan_spec = _spec("gfs", "GFS MSLP", "GFS")
    o.current = _spec("nam", "NAM MSLP", "NAM")
    o._fan_aim()
    assert running.killed
    assert "gfs" not in o._fan_parked


def test_an_idle_page_resumes_the_paused_model(monkeypatch):
    sent = _kills(monkeypatch)
    o = Owner()
    o.whole = True
    running = Proc(7)
    o._fan_parked["gfs"] = {
        "proc": running,
        "spec": _spec("gfs", "GFS MSLP", "GFS"),
        "out": ["still in the window"],
        "hours": [],
        "run": "",
        "tried": None,
        "live": {},
        "paused_at": 0.0,
        "run_s": 3.0,
    }
    o.current = _spec("nam", "NAM MSLP", "NAM")
    o._fan_seen = ("nam", 0.0)
    o._fan_tick()
    assert (7, signal.SIGCONT) in sent
    assert o._fan_proc is running
    assert o.built == []
    assert "still in the window" in o._fan_out


def test_a_paused_lane_does_not_hold_a_slot():
    import fb_limits

    class Live:
        def state(self):
            return type("S", (), {"value": 2})()

    proc = Live()
    fb_limits._LANES.add(proc)
    try:
        fb_limits.note_paused(proc, True)
        held = fb_limits.lanes_running()
        fb_limits.note_paused(proc, False)
        assert fb_limits.lanes_running() == held + 1
        assert fb_limits.is_paused(proc) is False
    finally:
        fb_limits.note_paused(proc, False)
        fb_limits._LANES.discard(proc)


def test_the_activity_sentence_names_the_model_on_the_wire():
    o = Owner()
    o._fan_proc = Proc(1)
    o._fan_spec = _spec("nam", "MSLP — CONUS F000–F011", "NAM 12 km")
    o._fan_run_at = 0.0
    o._fan_run_s = 75
    o._fan_out = ["    NAM 12 km: humidity sits on its own vertical-level set"]
    said = G._fan_activity(o)
    assert "NAM 12 km" in said and "1:15" in said
    assert "humidity" in said


def _parked(proc, key="gfs"):
    return {"proc": proc, "spec": _spec(key, "GFS MSLP", "GFS"), "out": [],
            "hours": [], "run": "", "tried": None, "live": {},
            "paused_at": 0.0, "run_s": 0.0}


def test_a_pause_stops_the_children_too(monkeypatch):
    """The engine forks a child that downloads the NEXT piece's windows.
    SIGSTOP on the engine alone left that child on the wire."""
    sent = _kills(monkeypatch)
    monkeypatch.setattr(G, "_fan_tree", lambda pid: [pid, 501, 502])
    o = Owner()
    o._fan_proc = Proc(42)
    o._fan_spec = _spec("gfs", "GFS MSLP", "GFS")
    assert G._fan_park(o)
    assert sent == [(42, signal.SIGSTOP), (501, signal.SIGSTOP),
                    (502, signal.SIGSTOP)], "the engine first, then its tree"
    del sent[:]
    assert G._fan_unpark(o, "gfs")
    assert {(42, signal.SIGCONT), (501, signal.SIGCONT),
            (502, signal.SIGCONT)} <= set(sent)


def test_closing_the_app_does_not_leave_a_frozen_process(monkeypatch):
    """A stopped process never exits by itself. Nothing names it but the
    park record, so the teardown has to go through that."""
    _kills(monkeypatch)
    o = Owner()
    frozen = Proc(42)
    o._fan_parked["gfs"] = _parked(frozen)
    o._fan_later.append(_spec("nam", "NAM MSLP", "NAM"))
    G._fan_release_parked(o)
    assert frozen.killed
    assert o._fan_parked == {} and o._fan_later == []


def test_a_piece_that_died_while_paused_is_not_resumed(monkeypatch):
    _kills(monkeypatch)
    o = Owner()
    o._fan_done = W._fan_done.__get__(o)
    dead = Proc(42)
    o._fan_parked["gfs"] = _parked(dead)
    o._fan_done(_spec("gfs", "GFS MSLP", "GFS"), 9, finished=dead)
    assert "gfs" not in o._fan_parked
    assert [x["key"] for x in o._fan_later] == ["gfs"], \
        "idle time starts its next piece clean"


def test_a_resume_never_signals_pid_zero(monkeypatch):
    """kill(0, sig) is the launcher's own process group."""
    sent = _kills(monkeypatch)
    o = Owner()
    o._fan_parked["gfs"] = _parked(Proc(0))
    assert not G._fan_unpark(o, "gfs")
    assert sent == [] and o._fan_parked == {}
