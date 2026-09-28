"""The splash's two longest waits on a relaunch (2026-09-28): the world base
and the imagery pane's first sky. A launch 231 s long spent 119 s rebuilding
a base that was whole and an hour old, and sat out the sky's whole 75 s leash
because the last session's picture was over five minutes old.

On stand-ins that BORROW the launcher's methods -- no launcher, no WebEngine.
The warm's own half is web/test_prewarm_boot.py.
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
import json
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                          # noqa: E402


class _Proc:
    def __init__(self, text):
        self.text = text

    def readAllStandardOutput(self):
        return self.text.encode("utf-8")


class Launcher:
    _satrad_warm_said = G.WeatherLauncherApp.__dict__["_satrad_warm_said"]
    satrad_base_ready = G.WeatherLauncherApp.__dict__["satrad_base_ready"]
    satrad_warm_progress = G.WeatherLauncherApp.__dict__["satrad_warm_progress"]

    def __init__(self, said):
        self._satrad_boot_warm = _Proc(said)
        self._satrad_base_ready = False
        self._satrad_warm_line = ""
        self._satrad_boot = None


def test_a_base_that_will_do_is_said_and_opens_the_door():
    app = Launcher("WARM_BASE_OK 80\nWARM_LEVEL 1 0\n")
    app._satrad_warm_said()
    assert app.satrad_base_ready(), "the splash kept waiting on a whole base"
    assert "80 min old" in app._satrad_warm_line
    assert "behind the window" in app._satrad_warm_line
    assert app.satrad_warm_progress() == 1.0


def test_the_boot_warm_is_told_the_launch_horizon(monkeypatch, tmp_path):
    """Only the splash's warm opens on the disk's base: its argv carries
    the horizon. Captured from the real start method, not read off its
    source (a source read flakes while another session edits the file)."""
    from PyQt6.QtCore import QObject
    from PyQt6.QtWidgets import QApplication
    import fb_globe_overlays as GO
    QApplication.instance() or QApplication([])

    class Host(QObject):
        _satrad_warm_start = G.WeatherLauncherApp.__dict__["_satrad_warm_start"]
        _satrad_warm_done = lambda self, *a: None          # noqa: E731
        _satrad_warm_said = lambda self: None               # noqa: E731
        _satrad_first_lon = lambda self: -75.2              # noqa: E731

    seen = []
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(G, "HAVE_WEBENGINE", True)
    monkeypatch.setattr(G, "_start_lane",
                        lambda proc, program, args=None, **k: seen.append(args))
    h = Host()
    h._satrad_warm_start()
    assert seen, "the boot warm was not started"
    args = seen[0]
    i = args.index("--prewarm-boot-fresh")
    assert float(args[i + 1]) == GO.PREWARM_BOOT_FRESH_S


class Pane:
    _adopt = G.SatRadGlobePanel.__dict__["_adopt"]

    def __init__(self):
        self._blob = None
        self.based = []

    def _note_base(self, data):
        self.based.append(data)


def _bundle(tmp_path, age_s):
    p = tmp_path / "bundle.json"
    p.write_text(json.dumps({"sat": {"product": "sandwich", "frames": []},
                             "radar": None}), encoding="utf-8")
    t = time.time() - age_s
    os.utime(p, (t, t))
    return str(p)


def test_a_launch_opens_on_the_last_sky_up_to_two_hours_old(tmp_path):
    pane = Pane()
    pane._adopt(_bundle(tmp_path, 60 * 60))
    assert pane._blob and '"sat"' in pane._blob, \
        "an hour-old sky was thrown away and the splash waited on a fetch"
    assert G.GLOBE_OVERLAY_REFRESH_S < 60 * 60, \
        "an adopted sky this old must still be stale to the tick, so a " \
        "fresh one is fetched at once"


def test_a_sky_past_two_hours_is_not_opened_on(tmp_path):
    pane = Pane()
    pane._adopt(_bundle(tmp_path, G.GLOBE_OVERLAY_ADOPT_S + 600))
    assert pane._blob is None
