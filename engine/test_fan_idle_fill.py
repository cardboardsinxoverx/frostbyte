"""Idle time keeps building, the FrostByte Blend first; a fan's hour 0 is the
run's own F000; the Blend's ICON tier comes off the disk the second time.

Evan, 2026-09-21, at an East Pacific Blend fan reading "0 of 61 hours built"
under a status line that said "Saved": "it appears as if the process
finished, but no models are appearing ... filling in idled app time with
processing and downloading new model data, so that way it can already be
there when demanded", and then "the frostbyte blend would be slow because
you're having to mesh multiple models together, so this should be priority
for any model processed during idled time".

No launcher and no real process: the stand-in host borrows the rota's own
methods, the way test_fan_pause's does.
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
import bz2
import json
import os
from datetime import datetime, timezone

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                       # noqa: E402

W = G.WeatherLauncherApp
BLEND = W._FCST_BLEND_LABEL


def _spec(key, model, script="forecast_maps.py", hours=(0, 3, 6, 9)):
    hours = list(hours)
    return {"key": key, "label": f"{key} fan", "model": model,
            "frames": len(hours), "hours": hours, "step": 3, "fps": 8,
            "lead": hours[-1], "unit": "h",
            "command": ["py", script, "wind300", "--fhr",
                        f"{hours[0]}-{hours[-1]}/3", "--animate", "--fps", "8"]}


class Proc:
    def __init__(self, pid):
        self.pid = pid
        self.killed = False

    def processId(self):
        return self.pid

    def kill(self):
        self.killed = True


class Owner:
    """What _fan_idle reads, and nothing else: no card, no page."""
    _FCST_BLEND_LABEL = BLEND

    def __init__(self, built=None):
        self.fan_prebuild_enabled = True
        self._runners = set()
        self._fan_proc = None
        self._fan_parked = {}
        self._fan_later = []
        self._fan_fail = {}
        self._fan_seen = ("on-screen", 0.0)
        self._fan_recent_list = []
        self.built = []
        self._have = built or {}

    def _fan_lookup(self, key):
        hours = self._have.get(key, {})
        return {"hours": dict(hours), "skip": set()} if hours else None

    def _fan_build(self, spec):
        self._fan_proc = Proc(1000 + len(self.built))
        self._fan_spec = spec
        self.built.append(spec)


def _budget(monkeypatch, ok=True):
    monkeypatch.setattr(G, "_may_start_lane", lambda **_k: ok)


# -- what idle time builds, and in what order --------------------------------
def test_idle_time_builds_the_blend_before_anything_else(monkeypatch):
    _budget(monkeypatch)
    o = Owner()
    o._fan_recent_list = [_spec("gfs-wind300", "GFS"),          # newest
                          _spec("blend-wind300", BLEND)]
    assert G._fan_idle(o)
    assert o.built[0]["key"] == "blend-wind300", \
        "the Blend is the slow one to make on demand, so it goes first"


def test_the_blend_of_the_product_on_screen_comes_before_older_blends(
        monkeypatch):
    _budget(monkeypatch)
    o = Owner()
    o._fan_recent_list = [_spec("blend-thickness", BLEND)]
    o._fan_blend_twin = lambda: _spec("blend-of-the-screen", BLEND)
    assert G._fan_idle(o)
    assert o.built[0]["key"] == "blend-of-the-screen"


def test_a_fan_left_half_built_is_finished_first(monkeypatch):
    _budget(monkeypatch)
    o = Owner()
    o._fan_blend_twin = lambda: _spec("blend-of-the-screen", BLEND)
    o._fan_later = [_spec("blend-left-half-built", BLEND)]
    assert G._fan_idle(o)
    assert o.built[0]["key"] == "blend-left-half-built"
    assert o._fan_later == [], "it is filed again when its piece lands"


def test_idle_skips_whole_fans_the_screen_and_fans_cooling_down(monkeypatch):
    _budget(monkeypatch)
    import time
    o = Owner(built={"blend-whole": {0: "a", 3: "b", 6: "c", 9: "d"}})
    o._fan_seen = ("blend-on-screen", 0.0)
    o._fan_fail = {"blend-failed": (1, time.time() + 600)}
    o._fan_recent_list = [_spec("blend-on-screen", BLEND),
                          _spec("blend-whole", BLEND),
                          _spec("blend-failed", BLEND),
                          _spec("gfs-next", "GFS")]
    assert G._fan_idle(o)
    assert [s["key"] for s in o.built] == ["gfs-next"]


def test_idle_waits_its_turn_for_a_lane(monkeypatch):
    _budget(monkeypatch, ok=False)
    o = Owner()
    o._fan_later = [_spec("blend-left", BLEND)]
    assert not G._fan_idle(o)
    assert o.built == [] and [s["key"] for s in o._fan_later] == ["blend-left"]


def test_nothing_on_screen_to_build_is_idle_time_too(monkeypatch):
    """A product the model cannot draw leaves the recipe None: that is an
    idle lane, not a reason to sit on it."""
    _budget(monkeypatch)
    o = Owner()
    o._fan_recent_list = [_spec("blend-thickness", BLEND)]
    o.fcst_rng = object()
    o._fcst_anim_spec = lambda **_k: (None, "this model does not draw it")
    W._fan_tick(o)
    assert [s["key"] for s in o.built] == ["blend-thickness"]


def test_a_blend_is_known_by_its_model_or_its_flag():
    o = Owner()
    assert G._fan_is_blend(o, {"model": BLEND, "command": ["py", "fm.py"]})
    assert G._fan_is_blend(o, {"model": "", "command": ["py", "epac.py",
                                                        "wind300", "--blend"]})
    assert not G._fan_is_blend(o, {"model": "GFS", "command": ["py", "x.py"]})


# -- a pause does not hold a render's memory for good --------------------------
def test_a_long_pause_is_let_go_and_its_fan_continued_later(monkeypatch):
    """A paused Blend piece held 3.6 GB for fifty minutes (2026-09-21). What
    it had downloaded is on disk either way, so past FAN_PARK_MAX_S it goes,
    the whole tree with it, and idle time picks its fan up again."""
    import signal
    import time
    sent = []
    monkeypatch.setattr(G.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    monkeypatch.setattr(G, "_fan_tree", lambda pid: [pid, 501, 502])
    o = Owner()
    proc = Proc(42)
    spec = _spec("blend-wind300", BLEND)
    o._fan_parked = {"blend-wind300": {"proc": proc, "spec": spec,
                                       "paused_at": time.time() - 30}}
    assert not G._fan_expire_parked(o), "a pause of half a minute is kept"
    assert o._fan_parked and not proc.killed

    o._fan_parked["blend-wind300"]["paused_at"] = \
        time.time() - G.FAN_PARK_MAX_S - 1
    assert G._fan_expire_parked(o)
    assert o._fan_parked == {} and proc.killed
    assert (501, signal.SIGKILL) in sent and (502, signal.SIGKILL) in sent
    assert [s["key"] for s in o._fan_later] == ["blend-wind300"]


# -- a piece fills a gap and nothing else -------------------------------------
def test_a_piece_never_draws_an_hour_already_built_again():
    built = {h: "x" for h in range(3, 109, 3)}
    assert G._fan_leading_run([0, 111, 114], built, 24) == [0], \
        "a lost F000 is one piece; the hours after it are not redrawn"
    assert G._fan_leading_run([111, 114, 117], built, 2) == [111, 114]
    # hours the model does not post, between two missing ones, are no gap
    assert G._fan_leading_run([240, 252, 264], {}, 24) == [240, 252, 264]


def test_a_left_fan_is_continued_from_its_gap_only():
    o = Owner(built={"k": {h: "x" for h in range(3, 37, 3)}})
    spec = _spec("k", "GFS", hours=range(0, 49, 3))
    piece = G._fan_next_of(o, spec)
    assert piece["hours"] == [0]
    assert piece["command"][piece["command"].index("--fhr") + 1] == "0-3/3"
    assert piece["next_fhr"] == "39-48/3"


# -- a fan is judged by its own model -----------------------------------------
def test_a_fan_is_judged_by_its_own_models_cadence():
    assert G._fan_cadence("forecast_maps.py mslp --model hrrr --no-roads") == 3600
    assert G._fan_cadence("forecast_maps.py mslp --model nam3k") == 3600
    assert G._fan_cadence("epac_weather_maps.py wind300 --blend --no-roads") \
        == G.FAN_DEFAULT_REFRESH_S, "the adapters are the GFS, the Blend too"

    class Card:
        _fan_keep_s = W._fan_keep_s

        def _fan_refresh_s(self):
            return 3600          # the CARD is on the HRRR

    assert Card()._fan_keep_s("epac_weather_maps.py wind300 --blend") \
        == G.FAN_DEFAULT_REFRESH_S, \
        "a Blend fan built in idle time was pruned on the HRRR's hour"
    assert Card()._fan_keep_s("forecast_maps.py mslp --model gfs --run "
                              "2026092112") == float("inf")


# -- the fans looked at are remembered ----------------------------------------
def test_the_recent_list_survives_a_relaunch(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    script = tmp_path / "epac_weather_maps.py"
    script.write_text("")
    spec = _spec("stale-key", BLEND, script=str(script))
    app = Owner()
    del app._fan_recent_list                 # read from disk, like a launch
    G._fan_note_recent(app, _spec("gone", "GFS",
                                  script=str(tmp_path / "gone.py")), "GFS")
    G._fan_note_recent(app, spec, BLEND)
    with open(tmp_path / "_fan_recent.json", encoding="utf-8") as f:
        assert [s["model"] for s in json.load(f)] == [BLEND, "GFS"]

    fresh = Owner()
    del fresh._fan_recent_list
    got = G._fan_recent(fresh)
    assert [s["model"] for s in got] == [BLEND], \
        "an entry whose engine is gone is dropped"
    assert got[0]["key"] == G.fan_key(spec["command"]), \
        "the key is derived again, so a bumped chart epoch is followed"


def test_the_same_fan_on_screen_is_not_written_once_a_minute(tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    o = Owner()
    spec = _spec("k", "GFS")
    G._fan_note_recent(o, spec, "GFS")
    path = tmp_path / "_fan_recent.json"
    before = path.stat().st_mtime_ns
    os.utime(path, ns=(before - 10**9, before - 10**9))
    G._fan_note_recent(o, spec, "GFS")
    assert path.stat().st_mtime_ns == before - 10**9


def test_a_test_pick_never_reaches_the_running_apps_list():
    assert G.PREVIEW_ROOT == G._FAN_RECENT_HOME
    assert G._fan_recent_path() is None


def test_the_list_is_capped():
    o = Owner()
    for i in range(G.FAN_RECENT_MAX + 3):
        G._fan_note_recent(o, _spec(f"k{i}", "GFS"), "GFS")
    assert len(o._fan_recent_list) == G.FAN_RECENT_MAX
    assert o._fan_recent_list[0]["key"] == f"k{G.FAN_RECENT_MAX + 2}"


# -- the line under the grid ---------------------------------------------------
def test_the_line_under_the_grid_counts_hours_not_staged_saves():
    o = Owner()
    o._fan_proc = Proc(7)
    o._fan_spec = _spec("k", BLEND)
    o._fan_run_at = 0.0
    o._fan_run_s = 426
    o._fan_out = [
        "2026-09-21 14:26:44,700 INFO Fetching ICON 300 hPa (2026-09-21 12Z F003)...",
        "PROGRESS 0.470 Rendered F003 (2/4)...",
        "===== F003  (valid Mon 21 Sep 15Z) =====",
        "✅ Saved: /x/anim_epac_wind300/.stage-001/epac_wind_speed_f003.png"]
    said = G._fan_activity(o)
    assert "7:06" in said and "2 of 4 hours drawn" in said
    assert "Saved" not in said, "a staged still is not the piece finishing"
    assert "Fetching ICON 300 hPa" in said and "INFO" not in said


# -- the engines: a fan's hour 0 is the model by itself -----------------------
def test_observations_go_on_an_analysis_only(monkeypatch):
    import weather_maps as wm
    monkeypatch.setattr(wm, "FORECAST_HOUR", 0)
    monkeypatch.setattr(wm, "FORECAST_F000", False)
    assert wm.observed_now()
    monkeypatch.setattr(wm, "FORECAST_F000", True)
    assert not wm.observed_now(), "hour 0 of a run is the model by itself"

    def _no(*_a, **_k):
        raise AssertionError("fetched the obs of the hour for a model frame")

    monkeypatch.setattr(wm, "_water_weight", _no)
    monkeypatch.setattr(wm, "fetch_metar_obs", _no)
    assert wm.ingest_surface_obs(None, None, None, None, None) == ([], [])
    assert wm.stamp_metar_temperatures(None) == 0
    monkeypatch.setattr(wm, "FORECAST_F000", False)
    monkeypatch.setattr(wm, "FORECAST_HOUR", 12)
    assert not wm.observed_now()


def test_a_fan_asks_thredds_for_the_runs_own_f000(monkeypatch):
    """No time in the query is THREDDS's step nearest NOW: at 18Z a 12Z
    fan's "F000" was its F006, pixel for pixel."""
    import epac_weather_maps as ep
    asked = []

    class Q:
        def time(self, t):
            asked.append(t)

    run = datetime(2026, 9, 21, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(ep, "FHR", 0)
    monkeypatch.setattr(ep, "VALID_DT", run)
    ep._apply_fhr(Q())
    assert asked == [run] and ep._stamp_date() == run
    monkeypatch.setattr(ep, "VALID_DT", None)      # a still: the analysis
    ep._apply_fhr(Q())
    assert asked == [run]


def test_every_adapter_makes_hour_0_of_a_fan_the_runs_f000():
    import inspect
    names = sorted({G.SCRIPT_FILES[n] for n in W._FCST_REGION_SCRIPT.values()
                    if n != "fcst_maps"})
    assert len(names) >= 10, names
    for path in names:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        name = os.path.basename(path)
        assert "wm.FORECAST_F000 = bool(animate)" in src, name
        assert "if (RUN_DT and (h > 0 or animate)) else None" in src, name
        assert "if FHR > 0 else None" not in src, \
            f"{name} still sends no valid time at hour 0 somewhere"
    assert inspect  # noqa: the adapters are read, not imported


# -- the Blend's ICON tier is kept on disk -------------------------------------
def _grib(n=64):
    return b"GRIB" + b"\0" * n + b"7777"


class _Resp:
    def __init__(self, content, code=200):
        self.content, self.status_code = content, code


def test_an_icon_field_is_downloaded_once(tmp_path, monkeypatch):
    import weather_maps as wm
    import fb_fcst_cache as fc
    monkeypatch.setattr(fc, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fc, "DISABLED", False)
    gets = []

    class S:
        def get(self, url, timeout=None):
            gets.append(url)
            return _Resp(bz2.compress(_grib()))

    monkeypatch.setattr(wm, "_icon_session", lambda: S())
    url = wm._icon_url("icon", datetime(2026, 9, 21, 12), 6, "u", "U", 300)
    for _ in range(2):
        p = wm._icon_download(url)
        with open(p, "rb") as f:
            assert f.read() == _grib()
        os.unlink(p)
    assert gets == [url], "the second read of a posted field went to DWD"


def test_a_cut_short_icon_reply_is_not_kept(tmp_path, monkeypatch):
    import weather_maps as wm
    import fb_fcst_cache as fc
    monkeypatch.setattr(fc, "CACHE_ROOT", str(tmp_path))
    monkeypatch.setattr(fc, "DISABLED", False)
    monkeypatch.setattr(wm, "_icon_session", lambda: type(
        "S", (), {"get": lambda self, url, timeout=None:
                  _Resp(bz2.compress(b"GRIB-truncated"))})())
    url = wm._icon_url("icon", datetime(2026, 9, 21, 12), 6, "v", "V", 300)
    assert wm._icon_download(url) is None
    assert not any(files for _r, _d, files in os.walk(tmp_path))


def test_the_icon_mesh_is_kept_without_its_cycle():
    import weather_maps as wm
    a, b = (wm._ICON_DIR.format(model="icon", hh=hh, var="clat")
            + f"icon_global_icosahedral_time-invariant_20260921{hh:02d}"
              "_CLAT.grib2.bz2" for hh in (0, 12))
    assert wm._icon_cache_key(a) == wm._icon_cache_key(b)
    assert "static" in wm._icon_cache_key(a)


def test_a_levels_fields_come_down_side_by_side(monkeypatch):
    import threading
    import time
    import weather_maps as wm
    at_once = []
    live = []
    lock = threading.Lock()

    def _dl(url):
        with lock:
            live.append(url)
            at_once.append(len(live))
        time.sleep(0.05)
        with lock:
            live.remove(url)
        return url.upper()

    monkeypatch.setattr(wm, "_icon_download", _dl)
    assert wm._icon_download_many(["a", "b", "c"]) == ["A", "B", "C"]
    assert max(at_once) > 1
