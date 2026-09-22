"""Live frames: a fan's hours reach the model page one by one, as rendered.

Evan, 2026-09-16, after the page was fixed: "it just takes stuff a while to
load after being selected. what makes college of dupage's page load faster?"
Part of the answer is that COD's grid fills as their server finishes each
hour. Ours filed a twelve-hour piece only when its last hour was done — a
dark grid for minutes — and made the web proxy of each frame in a lane
AFTER the piece landed, so the page decoded 7 MB PNGs meanwhile.

What this pins: weather_maps.render_hours tells the caller about each frame
the moment it exists; forecast_maps moves that frame into the animation
folder, writes its proxy and announces it on an ANIM_FRAME line; the rota
files that line as it arrives (test_meso_products_layout covers the GUI
half). Engine-only here — no launcher, no lane.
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

import pytest
from PIL import Image


def _png(path, w=64, h=40):
    Image.new("RGB", (w, h), (30, 40, 50)).save(path)


def test_render_hours_reports_each_frame_as_it_lands(tmp_path, monkeypatch):
    import weather_maps as wm
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "1")   # the sequential path
    seen = []
    hours = [0, 3, 6]

    def set_hour(h):
        set_hour.h = h

    def dispatch():
        _png(os.path.join(wm.OUTPUT_DIR, f"fcst_gfs_mslp_f{set_hour.h:03d}.png"))

    def out_for(i):
        return str(tmp_path / f".stage-{i:03d}")

    def on_frame(idx, h, names):
        seen.append((idx, h, names, os.path.exists(os.path.join(out_for(idx), names[0]))))

    made = wm.render_hours(hours, set_hour, dispatch, out_for, on_frame=on_frame)
    assert sorted(made) == [0, 1, 2]
    assert [(i, h) for i, h, _n, _e in seen] == [(0, 0), (1, 3), (2, 6)]
    assert all(e for _i, _h, _n, e in seen), "the hook fired before the frame existed"
    assert seen[1][2] == ["fcst_gfs_mslp_f003.png"]


def test_a_landed_hour_is_moved_proxied_and_announced(tmp_path, capsys):
    import forecast_maps as fm
    import fb_model_web
    frames_dir = tmp_path / "anim_fcst_gfs_mslp_20260916120000"
    stage = tmp_path / ".stage-004"
    frames_dir.mkdir()
    stage.mkdir()
    _png(stage / "fcst_gfs_mslp_f012_20260916_1200.png", 3600 // 4, 2304 // 4)

    dst = fm._live_frame_move(str(frames_dir), 4, 12, str(stage),
                              ["fcst_gfs_mslp_f012_20260916_1200.png"])
    assert dst == str(frames_dir / "frame_004.png"), "numbered by the hour's index"
    assert os.path.exists(dst) and not os.path.exists(stage / "fcst_gfs_mslp_f012_20260916_1200.png")
    assert fb_model_web.has_proxy(dst), "the web proxy must exist before the page hears of the frame"
    out = capsys.readouterr().out.splitlines()
    assert f"ANIM_FRAME 4 12 {dst}" in out

    # A frame with a map carries its own georeference sidecar, stamped with
    # the run, the moment it lands — the still's copy stays in the stage for
    # the end-of-run sweep into the day folder.
    import json
    name = "nw_fcst_gfs_vorticity_f015_500mb_20260916_2100Z.png"
    _png(stage / name, 900, 576)
    (stage / (name + ".geo.json")).write_text(json.dumps(
        {"axes_px": [10, 10, 800, 500], "extent": [-129.0, -100.75, 36.75, 52.0]}))
    dst = fm._live_frame_move(str(frames_dir), 5, 15, str(stage), [name], run="2026091606")
    assert fb_model_web.geo(dst)["extent"] == [-129.0, -100.75, 36.75, 52.0]
    assert fb_model_web.run_stamp(dst) == "2026091606"
    assert os.path.exists(stage / (name + ".geo.json"))

    # an hour that yielded two files is left to the end-of-run move
    _png(stage / "a.png"); _png(stage / "b.png")
    assert fm._live_frame_move(str(frames_dir), 5, 15, str(stage), ["a.png", "b.png"]) is None
    assert os.path.exists(stage / "a.png")


def test_the_fan_lane_asks_for_live_frames():
    """The rota's lane sets the switch; a person's own --animate keeps the
    numbering it always had (see forecast_maps' end-of-run move)."""
    import inspect
    import frostbyte_gui as G
    src = inspect.getsource(G.WeatherLauncherApp._fan_build)
    assert 'env["FB_FRAMES_LIVE"] = "1"' in src
    src = inspect.getsource(G.WeatherLauncherApp._fan_read)
    assert "ANIM_FRAME" in src and "_fan_register_live" in src


def test_every_fan_engine_names_its_cycle_before_its_first_frame():
    """A 'Latest' fan is built a piece at a time and every piece resolves
    'Latest' for itself, so the rota has to know which model run each piece
    drew — or the hours that aged out first are rebuilt off the new cycle
    and served beside the old cycle's, one fan whose valid time steps
    backwards at a piece boundary. Every engine the forecast card can run as a
    fan says so on an ANIM_RUN line, before the first frame is announced."""
    import frostbyte_gui as G
    W = G.WeatherLauncherApp
    names = sorted(set(W._FCST_REGION_SCRIPT.values())
                   | set(W._FCST_POLAR_SCRIPT.values()))
    assert len(names) >= 13, names
    for name in names:
        path = G.SCRIPT_FILES[name]
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        said = src.find('print(f"ANIM_RUN {')
        assert said >= 0, f"{os.path.basename(path)} never names its run"
        first = src.find("made = wm.render_hours(")
        if first < 0:                        # the disc engines' own loop
            first = src.find('print(f"ANIM_FRAME {')
        assert 0 <= said < first, \
            f"{os.path.basename(path)} names its run after it starts drawing"


@pytest.mark.parametrize("names", [["only.png"]])
def test_live_numbering_matches_the_end_of_run_move(tmp_path, names):
    """When every hour yields one file the live path and the end-of-run move
    agree on the name: frame_<index>.png. A gap (an hour the model declined)
    stays a gap rather than shifting every later frame onto the wrong hour —
    the rota pairs names with the hours the engine reported, in order."""
    import forecast_maps as fm
    frames_dir = tmp_path / "anim"
    frames_dir.mkdir()
    for idx in (0, 2):                      # hour index 1 never came back
        stage = tmp_path / f".stage-{idx:03d}"
        stage.mkdir()
        _png(stage / names[0])
        assert fm._live_frame_move(str(frames_dir), idx, idx * 3, str(stage), names) \
            == str(frames_dir / f"frame_{idx:03d}.png")
    assert sorted(os.listdir(frames_dir)) == \
        ["frame_000.png", "frame_000.web.jpg", "frame_002.png", "frame_002.web.jpg"]


def _regional_adapters():
    import frostbyte_gui as G
    W = G.WeatherLauncherApp
    return sorted({G.SCRIPT_FILES[n] for n in W._FCST_REGION_SCRIPT.values()
                   if n != "fcst_maps"})


def test_every_regional_fan_engine_announces_its_frames_and_can_skip_the_mp4():
    """The fan rota's lane sets FB_FRAMES_LIVE and FB_NO_MP4 for every engine
    it runs. The regional adapters (ATL…MIDEAST, the polar sectors and
    GLOBAL) honored neither: they encoded a per-piece MP4 nobody plays, and
    said nothing about which hour each frame was, so a first piece, whose
    F000 still carries no _fNNN tag, could not be paired with its hours and
    was rendered again every lap."""
    paths = _regional_adapters()
    assert len(paths) >= 10, paths
    for path in paths:
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        name = os.path.basename(path)
        assert 'os.environ.get("FB_FRAMES_LIVE")' in src, \
            f"{name} ignores FB_FRAMES_LIVE"
        # AS EACH FRAME LANDS (2026-09-21): the adapters announced every
        # hour only after the last one was drawn, and a seven-minute Blend
        # piece left the page's grid dark the whole time
        assert "on_frame=_live_frame if live else None" in src, \
            f"{name} announces its frames only at the end of the piece"
        assert "wm.place_fan_frame(" in src, f"{name} never announces a frame"
        assert 'os.environ.get("FB_NO_MP4")' in src, f"{name} ignores FB_NO_MP4"


def test_an_adapter_hour_is_placed_parked_and_announced_as_it_lands(
        tmp_path, capsys):
    """wm.place_fan_frame: a COPY into the anim folder under the hour's
    index, with its own run-stamped sidecar and web proxy, the still parked
    in the output dir as the adapters always kept it, and the ANIM_FRAME
    line last -- the page must be able to decode the frame when it hears."""
    import json
    import weather_maps as wm
    import fb_model_web
    frames_dir, stage, keep = (tmp_path / "anim", tmp_path / ".stage-002",
                               tmp_path / "out")
    for d in (frames_dir, stage, keep):
        d.mkdir()
    name = "epac_wind_speed_f006_300mb_20260921_1800Z.png"
    _png(stage / name, 900, 576)
    (stage / (name + ".geo.json")).write_text(json.dumps(
        {"axes_px": [10, 10, 800, 500], "extent": [-140.0, -75.0, 0.0, 35.0]}))

    dst = wm.place_fan_frame(str(frames_dir), 2, 6, str(stage), [name],
                             str(keep), run="2026092112")
    assert dst == str(frames_dir / "frame_002.png"), "numbered by the hour's index"
    assert os.path.isfile(dst) and os.path.isfile(keep / name), \
        "the frame is a copy and the still is parked, as at the end of a piece"
    assert not os.path.exists(stage / name)
    assert fb_model_web.has_proxy(dst)
    assert fb_model_web.run_stamp(dst) == "2026092112"
    assert fb_model_web.geo(dst)["extent"] == [-140.0, -75.0, 0.0, 35.0]
    assert capsys.readouterr().out.splitlines()[-1] == f"ANIM_FRAME 2 6 {dst}"

    # an hour that yielded two files is left to the end-of-run move
    _png(stage / "a.png"); _png(stage / "b.png")
    assert wm.place_fan_frame(str(frames_dir), 3, 9, str(stage),
                              ["a.png", "b.png"], str(keep)) is None
    assert os.path.exists(stage / "a.png")


def test_a_regional_adapter_skips_the_mp4_when_asked(tmp_path, monkeypatch,
                                                     capsys):
    import atl_weather_maps as atl
    frames = []
    for i in range(2):
        p = tmp_path / f"frame_{i:03d}.png"
        _png(p)
        frames.append(str(p))
    monkeypatch.setattr(atl, "_find_ffmpeg", lambda: "/usr/bin/ffmpeg")

    def _no_encode(*_a, **_k):
        raise AssertionError("encoded an MP4 the lane asked it to skip")
    monkeypatch.setattr(atl.subprocess, "run", _no_encode)
    monkeypatch.setenv("FB_NO_MP4", "1")
    atl._finish_animation(str(tmp_path), frames, 8)
    out = capsys.readouterr().out
    assert "ANIM_MP4 NONE" in out and "skipped (FB_NO_MP4)" in out
