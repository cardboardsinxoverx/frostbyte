"""GFS posts every three hours all the way to F384, and forecast_maps says so.

UCAR's GFS 0.25 deg collection was once 12-hourly past F240, and
forecast_maps kept snapping to that ladder after the feed changed: asked for
F243-F264 it drew F252 and F264 only, the fan rota skip-listed the other
hours for good, and the polar disc engine (which asks for the hours as
given) drew them. Probed 2026-09-17 on the 2026-09-16 18Z run: the isobaric
time axis is 129 points, 0-384 h at 3 h, and the precipitation axis carries a
run-total (0, F) record at every 3-h step to F384 -- so a 6-hour total past
F240 is plain differencing, like every hour before it.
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
from datetime import datetime, timezone


def test_hours_past_f240_stay_on_the_three_hour_ladder(monkeypatch):
    import forecast_maps as fm
    monkeypatch.setattr(fm, "MODEL", "gfs")
    asked = list(range(234, 268, 3))
    assert fm._preflight_hours(asked, "vort500") == asked
    assert fm._preflight_hours([381, 384], "vort500") == [381, 384]
    # an off-ladder hour still snaps, to the nearest 3-hourly one
    assert fm._preflight_hours([244], "vort500") == [243]


def test_six_hour_precip_is_built_past_f240(monkeypatch):
    import forecast_maps as fm
    monkeypatch.setattr(fm, "MODEL", "gfs")
    assert fm._preflight_hours([246, 252, 384], "p6") == [246, 252, 384]
    assert fm._reachable_max("p6") == 384
    monkeypatch.setattr(fm, "RUN_DT", datetime(2026, 9, 16, 18, tzinfo=timezone.utc))
    monkeypatch.setattr(fm, "FHR", 249)
    monkeypatch.setattr(fm, "VALID_DT", None)
    assert fm._accum_cadence() == 3
    assert fm._snap_to_cadence() == 249, "F249 is a posted precip record, not F252"


def test_the_notes_say_three_hourly():
    import forecast_maps as fm
    assert "240" not in fm.MODELS["gfs"]["step_note"]
