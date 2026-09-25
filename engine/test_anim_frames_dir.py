"""Two animations started in the same second get two folders, not one.

An --animate run keeps EVERYTHING it owns inside its frames folder: the
per-hour staging dirs (.stage-NNN), the collected frame_NNN.png and anim.mp4.
The folder was named for the UTC second the run reached that line and claimed
with makedirs(exist_ok=True), so two runs that agreed on the name shared all
of it -- and the first to finish parked every still out of the staging dirs
and removed them, leaving the second to die on shutil.copy2 of a frame that
was no longer there.

Asking the Charts loop for BOTH looks is that race by construction: the two
runs are spawned back to back with identical argv and differ only by FB_LITE
in the child env, so they reach the line in the same second every time, and
the minimal one -- spawned second, so a hair behind -- was always the one
robbed (Evan, 2026-09-22: "one of them craps out and it's always been the
minimal product").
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
import concurrent.futures
import os
import re

import pytest

import weather_maps as wm

# Every engine that builds a fan of its own. The two polar discs are in here
# because their private helper now delegates to wm's rather than keeping a
# third copy of the rule.
ENGINES = [
    "weather_maps.py", "forecast_maps.py", "us_weather_maps.py",
    "atl_weather_maps.py", "epac_weather_maps.py", "cpac_weather_maps.py",
    "weather_maps_wpac.py", "eu_weather_maps.py", "au_weather_maps.py",
    "mideast_weather_maps.py", "arctic_weather_maps.py",
    "antarctica_weather_maps.py", "arctic_forecast_maps.py",
    "antarctica_forecast_maps.py", "arctic_polar.py", "antarctica_polar.py",
]

HERE = _fb_sources.ROOT


def test_same_second_callers_never_share_a_folder(tmp_path):
    with concurrent.futures.ThreadPoolExecutor(12) as pool:
        made = list(pool.map(
            lambda _: wm.new_frames_dir(str(tmp_path), "anim_epac_vort500"),
            range(12)))
    assert len(set(made)) == len(made), "a folder was handed to two runs"
    assert all(os.path.isdir(d) for d in made), "the folder is claimed, not just named"
    assert all(os.path.dirname(d) == str(tmp_path) for d in made)


def test_the_folder_is_claimed_before_it_is_returned(tmp_path):
    """The claim IS the guard, so a name already on disk is never handed out
    -- an abandoned folder from a crashed run must not be walked into."""
    (tmp_path / "anim_x_20260922181358").mkdir()
    made = wm.new_frames_dir(str(tmp_path), "anim_x")
    assert os.path.basename(made) != "anim_x_20260922181358"


@pytest.mark.parametrize("name", ENGINES)
def test_no_engine_builds_a_frames_folder_from_a_bare_timestamp(name):
    src = open(_fb_sources.source(name[:-3]), encoding="utf-8").read()
    for m in re.finditer(r"frames_dir = (.+)", src):
        line = m.group(1)
        assert "new_frames_dir(" in line, (
            f"{name}: a fan folder built some other way -- "
            f"if it is a timestamp, two runs will share it: {line!r}")
    assert "new_frames_dir(" in src, f"{name}: builds no fan folder any more?"
