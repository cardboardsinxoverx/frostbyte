"""The Pre-build switch means what it says, both ways, at once.

THE BUG THIS PINS. Turning the switch ON only reset the rota's "seen" recipe
and scheduled one tick, and that tick's first look at a recipe only RECORDS
it -- so nothing started until the minute tick after. Turning it OFF killed
the piece in flight, and the kill came back through _fan_done looking like a
crash: the recipe was unchanged, so it was not "aimed away", and a
30-minute failure cooldown was booked on it. Switch OFF, then ON a minute
later, and pre-build sat idle on the very product it was pointed at for half
an hour.

The real WeatherLauncherApp methods run here on a stand-in owner, so no
launcher is built and no process is started.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                       # noqa: E402

W = G.WeatherLauncherApp
SPEC = {"key": "forecast_maps.py mslp --model gfs", "label": "GFS MSLP",
        "frames": 12, "hours": list(range(0, 36, 3)), "fps": 8,
        "command": ["py", "forecast_maps.py", "mslp"]}


class _Proc:
    def __init__(self):
        self.killed = False

    def kill(self):
        self.killed = True

    def deleteLater(self):
        pass


class _Owner:
    _save_fan_prebuild_pref = W._save_fan_prebuild_pref
    _fan_aim = W._fan_aim
    _fan_tick = W._fan_tick
    _fan_done = W._fan_done
    _fan_say_failed = W._fan_say_failed
    _fan_complaint = staticmethod(W._fan_complaint)

    def __init__(self, enabled):
        self.fan_prebuild_enabled = enabled
        self.fcst_rng = object()           # the Products page exists
        self._runners = set()
        self.model_browser = None
        self.built = []
        self.saved = []
        self.ana_ticks = []

    def _ana_tick(self, asked=False):
        # The switch drives the analysis lane too (the Charts page's other
        # side); this stand-in has no analysis side, so it only records.
        self.ana_ticks.append(asked)

    def _update_config(self, **kv):
        self.saved.append(kv)

    def _error(self, msg):
        raise AssertionError(msg)

    def _fcst_anim_spec(self, **_kw):
        return dict(SPEC), ""

    def _fan_next_piece(self, spec):
        return spec

    def _fan_build(self, spec):
        proc = _Proc()
        self._fan_proc = proc
        self._fan_spec = spec
        self.built.append(proc)


def _lanes_free(monkeypatch):
    monkeypatch.setattr(G, "_may_start_lane", lambda *a, **k: True)


def test_switching_on_starts_the_build_now(monkeypatch):
    _lanes_free(monkeypatch)
    o = _Owner(enabled=False)
    o._save_fan_prebuild_pref(True)
    assert o.saved == [{"fan_prebuild_enabled": True}]
    assert len(o.built) == 1, "ON did nothing until a later tick"


def test_switching_on_while_blocked_leaves_the_recipe_settled(monkeypatch):
    """A run of the user's own holds the lane; the next minute tick builds,
    rather than spending that tick only recording the recipe."""
    _lanes_free(monkeypatch)
    o = _Owner(enabled=False)
    o._runners = {"a user job"}
    o._save_fan_prebuild_pref(True)
    assert o.built == []
    o._runners = set()
    o._fan_tick()
    assert len(o.built) == 1


def test_off_kills_the_piece_without_booking_a_failure(monkeypatch):
    _lanes_free(monkeypatch)
    o = _Owner(enabled=True)
    o._fan_aim()                                   # a piece is rendering
    proc = o.built[-1]
    o._save_fan_prebuild_pref(False)
    assert proc.killed
    o._fan_done(o._fan_spec, 9, proc)              # the kill's finish
    assert SPEC["key"] not in getattr(o, "_fan_fail", {}), \
        "the switch's kill was booked as the recipe failing"
    assert getattr(o, "_fan_proc", None) is None
    assert len(o.built) == 1, "a switched-off rota started another piece"

    o._save_fan_prebuild_pref(True)                # ON again a minute later
    assert len(o.built) == 2, "pre-build stayed idle after OFF then ON"


def test_off_then_on_before_the_kill_lands(monkeypatch):
    """The finish of the killed piece can arrive after the switch is back on;
    it is still the switch's kill, and the rota carries straight on."""
    _lanes_free(monkeypatch)
    o = _Owner(enabled=True)
    o._fan_aim()
    proc = o.built[-1]
    o._save_fan_prebuild_pref(False)
    o._save_fan_prebuild_pref(True)                # the lane is still busy
    assert len(o.built) == 1
    o._fan_done(o._fan_spec, 9, proc)
    assert SPEC["key"] not in getattr(o, "_fan_fail", {})
    assert len(o.built) == 2, "the rota did not carry on after the kill landed"


def test_a_real_crash_still_cools_the_recipe_down(monkeypatch):
    _lanes_free(monkeypatch)
    o = _Owner(enabled=True)
    o._fan_aim()
    proc = o.built[-1]
    o._fan_done(o._fan_spec, 1, proc)              # died on its own
    n, until = o._fan_fail[SPEC["key"]][:2]
    assert n == 1 and until > 0
