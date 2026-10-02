"""A degraded animation frame keeps its .softfail.json, under the frame's name.

save_map_buf writes <png>.softfail.json beside a chart that lost a layer. An
--animate run renders each hour into a staging folder and moves the PNG into
the animation folder as frame_NNN.png; the sidecar was left behind and swept
into the output dir under the STAGE name, beside a file that does not exist,
while the degraded frame carried no marker. Both moves (the fan rota's live
one and the end-of-run one) now take the sidecar along.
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
import io
import json
import os
from datetime import datetime, timezone

from PIL import Image


def _png_buf():
    buf = io.BytesIO()
    Image.new("RGB", (64, 40), (30, 40, 50)).save(buf, "PNG")
    buf.seek(0)
    return buf


def test_follow_renames_the_ledger_with_the_figure(tmp_path):
    import fb_softfail
    src = tmp_path / "fcst_gfs_vort500_f003.png"
    src.write_bytes(b"png")
    fb_softfail.reset()
    fb_softfail.note("jet max hatching", RuntimeError("boom"))
    assert fb_softfail.attach(str(src))
    dst = tmp_path / "anim" / "frame_001.png"
    dst.parent.mkdir()
    assert fb_softfail.follow(str(src), str(dst)) == f"{dst}.softfail.json"
    assert not os.path.exists(f"{src}.softfail.json")
    payload = json.loads(open(f"{dst}.softfail.json", encoding="utf-8").read())
    assert payload["output"] == "frame_001.png" and payload["degraded"]
    assert fb_softfail.follow(str(src), str(dst)) is None, "nothing left to move"


def test_live_frame_move_takes_the_sidecar(tmp_path):
    import fb_softfail
    import forecast_maps as fm
    frames_dir = tmp_path / "anim_fcst_gfs_vort500_20260916180000"
    stage = tmp_path / ".stage-001"
    frames_dir.mkdir()
    stage.mkdir()
    name = "fcst_gfs_vort500_f003_20260916_2100.png"
    Image.new("RGB", (64, 40)).save(stage / name)
    fb_softfail.reset()
    fb_softfail.note("jet max hatching", RuntimeError("boom"))
    fb_softfail.attach(str(stage / name))
    dst = fm._live_frame_move(str(frames_dir), 1, 3, str(stage), [name])
    assert os.path.exists(f"{dst}.softfail.json")
    assert not os.path.exists(stage / f"{name}.softfail.json")


def test_end_of_run_move_takes_the_sidecar(tmp_path, monkeypatch, capsys):
    """forecast_maps.main --animate end to end, offline: a stand-in product
    saves through the real save_map_buf and loses a layer at F003 only."""
    import fb_softfail
    import forecast_maps as fm
    import weather_maps as wm
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "1")
    monkeypatch.setenv("FB_NO_MP4", "1")
    monkeypatch.delenv("FB_FRAMES_LIVE", raising=False)
    for mod, name in ((fm, "MODEL"), (fm, "FHR"), (fm, "VALID_DT"), (fm, "RUN_DT"),
                      (fm, "RUN_PIN"), (fm, "HOURS_SPAN"), (fm, "DRAW_FRONTS"),
                      (fm, "_PIN_CAT"), (wm, "OUTPUT_DIR")):
        monkeypatch.setattr(mod, name, getattr(mod, name))
    for name in wm._ENGINE_DEFAULTS:
        monkeypatch.setattr(wm, name, getattr(wm, name))
    wm.OUTPUT_DIR = str(out)

    def resolve(command=None, need_fhr=0, first_fhr=None):   # the engine's own signature since c8d27f6
        fm.RUN_DT = datetime(2026, 9, 16, 18, tzinfo=timezone.utc)

    def product():
        if fm.FHR == 3:
            fb_softfail.note("jet max hatching", RuntimeError("boom"))
        wm.save_map_buf(_png_buf(), os.path.join(
            wm.OUTPUT_DIR, f"fcst_gfs_vort500_f{fm.FHR:03d}.png"))

    monkeypatch.setattr(fm, "_resolve_run", resolve)
    monkeypatch.setattr(fm, "_apply_model_patches", lambda: None)
    monkeypatch.setitem(fm.COMMANDS, "vort500", product)
    fb_softfail.reset()
    fm.main(["vort500", "--model", "gfs", "--fhr", "0-6/3", "--animate"])

    anim = [d for d in os.listdir(out) if d.startswith("anim_fcst_gfs_vort500_")]
    assert len(anim) == 1, os.listdir(out)
    frames = out / anim[0]
    assert os.path.exists(frames / "frame_001.png.softfail.json"), sorted(os.listdir(frames))
    assert not os.path.exists(frames / "frame_000.png.softfail.json")
    orphans = [fn for fn in os.listdir(out) if fn.endswith(".softfail.json")]
    assert orphans == [], "a sidecar was left beside a chart that is not there"
