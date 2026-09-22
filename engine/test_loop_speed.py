"""A model loop renders into its MP4 faster, and not one pixel differently.

Where a loop's time went (2026-09-21), and what each test here pins:

* Matplotlib's zlib level 6 on every 3600-px frame, 0.4-1.4 s a frame
  (fb_anim.frame_pngs).
* libx264's medium preset on the MP4, ~5 s after the last frame, the moment
  the person is watching the bar (fb_anim.x264). Also a framing bug: an
  odd-sized frame was RESAMPLED one pixel smaller (fb_anim.fit_filter).
* The upper-air gridder triangulating the same model grid again for every
  frame, level and omega, ~0.4 s each time (weather_maps._ua_mesh).
* The terrain overlay re-read and re-shaded for every frame of the same box,
  ~0.2 s (fb_topo._SHADE_MEMO).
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
import os
import re
import shutil
import subprocess

import numpy as np
import pytest

import fb_anim

HERE = _fb_sources.ROOT


def _figure():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig = plt.figure(figsize=(6, 4), dpi=100, facecolor="#1A1A1A")
    ax = fig.add_axes([0.1, 0.1, 0.8, 0.8])
    x = np.linspace(0, 12, 200)
    X, Y = np.meshgrid(x, x)
    ax.contourf(X, Y, np.sin(X) * np.cos(Y) + 0.05 * X, 20, cmap="viridis")
    ax.set_title("frame", color="w")
    return fig


def _png(fig, **kw):
    b = io.BytesIO()
    fig.savefig(b, format="png", dpi=100, facecolor=fig.get_facecolor(), **kw)
    return b.getvalue()


def _pixels(data):
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(data)))


def _level_seen():
    """The compress_level Pillow is actually handed by a savefig."""
    from PIL import Image
    seen = []
    orig = Image.Image.save

    def spy(self, fp, format=None, **params):
        seen.append(params.get("compress_level"))
        return orig(self, fp, format, **params)
    return seen, spy


def test_a_frame_png_is_written_fast_and_pixel_identical(monkeypatch):
    from PIL import Image
    seen, spy = _level_seen()
    monkeypatch.setattr(Image.Image, "save", spy)
    fig = _figure()
    plain = _png(fig)
    with fb_anim.frame_pngs():
        fast = _png(fig)
        _png(fig, pil_kwargs={"compress_level": 9})
    after = _png(fig)
    assert seen == [None, fb_anim.FRAME_PNG_LEVEL, 9, None], \
        "the level is the frame's inside the block, a save's own outside it"
    assert np.array_equal(_pixels(plain), _pixels(fast)), "PNG is lossless"
    assert after == plain


def test_savefigs_own_keywords_still_reach_the_writer():
    """print_figure hands facecolor/dpi/... only to a method whose signature
    and __module__ are Matplotlib's; a bare wrapper raised TypeError."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    fig = _figure()
    with fb_anim.frame_pngs():
        data = _png(fig, bbox_inches="tight", edgecolor="w")
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert FigureCanvasAgg.print_png.__module__.startswith("matplotlib.")


def test_off_and_the_kill_switch_leave_matplotlibs_level(monkeypatch):
    from PIL import Image
    seen, spy = _level_seen()
    monkeypatch.setattr(Image.Image, "save", spy)
    fig = _figure()
    with fb_anim.frame_pngs(False):
        _png(fig)
    monkeypatch.setenv("FB_ANIM_FAST", "0")
    with fb_anim.frame_pngs():
        _png(fig)
    assert seen == [None, None]
    assert fb_anim.x264() == fb_anim.X264_OLD


@pytest.mark.skipif("fork" not in __import__("multiprocessing").get_all_start_methods(),
                    reason="the pool only exists where fork does")
def test_every_frame_of_a_range_is_written_fast_and_a_single_chart_is_not(
        tmp_path, monkeypatch):
    """Hour 0 renders in the parent and the rest in forked workers; each must
    have the level on while it draws. A single chart keeps Matplotlib's."""
    import weather_maps as wm
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "2")
    monkeypatch.setattr(wm, "_available_mb", lambda: 64000.0)
    state = {}

    def set_hour(h):
        state["h"] = h

    def dispatch():
        # the level this frame is drawn under, in the file's own name
        name = f"f{state['h']:03d}_level{fb_anim._LEVEL}.png"
        open(os.path.join(wm.OUTPUT_DIR, name), "wb").write(b"png")

    made = wm.render_hours([0, 3, 6], set_hour, dispatch,
                           lambda i: str(tmp_path / f".stage-{i:03d}"))
    lv = fb_anim.FRAME_PNG_LEVEL
    assert made == {0: [f"f000_level{lv}.png"], 1: [f"f003_level{lv}.png"],
                    2: [f"f006_level{lv}.png"]}
    assert fb_anim._LEVEL is None, "the parent's level goes back after a frame"

    one = wm.render_hours([9], set_hour, dispatch,
                          lambda i: str(tmp_path / "single"))
    assert one == {0: ["f009_levelNone.png"]}


def test_an_odd_frame_is_padded_to_even_never_resampled(tmp_path):
    from PIL import Image
    p = tmp_path / "frame_000.png"
    Image.new("RGBA", (3601, 2449)).save(p)
    assert fb_anim.png_size(str(p)) == (3601, 2449)
    vf = fb_anim.fit_filter(str(p))
    assert vf.startswith("scale=3602:2450:") and "pad=3602:2450:" in vf, \
        "rounded down, a 2449-row frame was resampled to 2448 rows"
    assert fb_anim.fit_filter(str(tmp_path / "missing.png")) == \
        "pad=ceil(iw/2)*2:ceil(ih/2)*2"
    assert fb_anim.png_size(None) is None


def test_every_model_loop_encodes_through_fb_anim():
    """Twelve engines carried their own copy of one ffmpeg line; a copy that
    comes back drifts from the others the day one of them is tuned."""
    engines = (["forecast_maps.py", "weather_maps.py", "weather_maps_wpac.py"]
               + [f"{r}_weather_maps.py" for r in (
                   "atl", "arctic", "au", "epac", "antarctica", "cpac", "eu",
                   "us", "mideast")])
    for name in engines:
        src = open(_fb_sources.source(name[:-3]),
                   encoding="utf-8").read()
        body = re.search(r"^def _finish_animation\(.*?(?=^def |\Z)", src,
                         re.S | re.M)
        assert body, f"{name} has no _finish_animation"
        assert "fb_anim.mp4_command(" in body.group(0), \
            f"{name} builds its own ffmpeg line"
        assert "plt.imread" not in body.group(0), \
            f"{name} decodes a whole frame to learn its size"
    gui = open(os.path.join(HERE, "frostbyte_gui.py"), encoding="utf-8").read()
    body = re.search(r"^def encode_loop_mp4\(.*?(?=^def |^class |\Z)", gui,
                     re.S | re.M).group(0)
    assert "fb_anim.x264()" in body and "fb_anim.fit_filter(" in body


def _ffmpeg():
    exe = shutil.which("ffmpeg")
    if not exe:
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception:                                # noqa: BLE001
            exe = None
    return exe


def test_the_mp4_holds_every_frame_at_an_even_size(tmp_path):
    exe = _ffmpeg()
    if not exe:
        pytest.skip("no ffmpeg on this machine")
    from PIL import Image
    frames = []
    for i in range(5):
        p = tmp_path / f"frame_{i:03d}.png"
        Image.new("RGB", (641, 481), (40 * i, 90, 160)).save(p)
        frames.append(str(p))
    out = str(tmp_path / "anim.mp4")
    cmd = fb_anim.mp4_command(exe, str(tmp_path), frames, 8, out)
    assert "veryfast" in cmd and cmd[-1] == out
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    probe = shutil.which("ffprobe")
    if not probe:
        assert os.path.getsize(out) > 0
        return
    info = subprocess.run(
        [probe, "-v", "error", "-select_streams", "v", "-count_frames",
         "-show_entries", "stream=width,height,nb_read_frames", "-of", "csv=p=0",
         out], capture_output=True, text=True, check=True).stdout.strip()
    assert info == "642,482,5"


# --- the frame-invariant work is done once ------------------------------------

def _upper(shift=0.0):
    """A small upper-air dict on a regular 40x60 grid (the scattered path)."""
    lon, lat = np.meshgrid(np.linspace(-130, -60, 60), np.linspace(20, 55, 40))
    f = np.sin(np.radians(lon * 3 + shift)) * np.cos(np.radians(lat * 4))
    return {"lon": lon, "lat": lat, "hgt": 5500 + 100 * f, "temp": 250 + 5 * f,
            "u": 20 * f, "v": -10 * f, "rh": 50 + 20 * f}


def _display(res=0.25):
    return np.meshgrid(np.arange(-125, -65, res), np.arange(25, 50, res))


@pytest.fixture
def delaunays(monkeypatch):
    """Every triangulation the gridder builds, counted, inside a range."""
    import scipy.spatial
    import weather_maps as wm
    built, real = [], scipy.spatial.Delaunay

    def counting(pts, *a, **k):
        built.append(len(pts))
        return real(pts, *a, **k)
    monkeypatch.setattr(scipy.spatial, "Delaunay", counting)
    monkeypatch.setattr(wm, "_UA_MESH", [])
    monkeypatch.delenv("FB_UA_MESH_CACHE", raising=False)
    wm._keep_frame_caches(True)
    yield built
    wm._keep_frame_caches(False)


def test_the_gridder_triangulates_a_grid_once_and_answers_the_same(
        delaunays, monkeypatch):
    import weather_maps as wm
    gx, gy = _display()
    monkeypatch.setenv("FB_UA_MESH_CACHE", "0")
    ref = [wm._interp_upper_to_grid_work(_upper(s), gx, gy) for s in (0, 30)]
    monkeypatch.setenv("FB_UA_MESH_CACHE", "1")
    delaunays.clear()
    got = [wm._interp_upper_to_grid_work(_upper(s), gx, gy) for s in (0, 30)]
    assert len(delaunays) == 1, "two frames on one grid triangulated it twice"
    for r, g in zip(ref, got):
        assert r is not None and g is not None
        assert all(np.array_equal(a, b, equal_nan=True) for a, b in zip(r, g)), \
            "a reused mesh must give exactly what building it again gives"
    gx2, gy2 = _display(0.5)
    wm._interp_upper_to_grid_work(_upper(), gx2, gy2)
    assert len(delaunays) == 2, "another display mesh is another mesh"
    assert not wm._UA_MESH[0][4].flags.writeable


def test_nothing_is_kept_outside_a_range(delaunays):
    """Interactive mode renders a chart INSIDE the GUI: a mesh kept past the
    chart would ride along in the app for as long as it is open."""
    import weather_maps as wm
    wm._keep_frame_caches(False)
    gx, gy = _display()
    for _ in range(2):
        wm._interp_upper_to_grid_work(_upper(), gx, gy)
    assert len(delaunays) == 2 and wm._UA_MESH == []


def test_the_kept_meshes_stay_inside_their_point_budget(delaunays,
                                                        monkeypatch):
    """A NAM 12 km grid is 263k points and ~70 MB of mesh; three of them in
    every frame worker is how a lane blows its memory budget."""
    import weather_maps as wm
    monkeypatch.setattr(wm, "_UA_MESH_MAX_PTS", 3000)       # 2400 a grid here
    for res in (0.25, 0.5):
        gx, gy = _display(res)
        wm._interp_upper_to_grid_work(_upper(), gx, gy)
    assert len(wm._UA_MESH) == 1, "two meshes kept past the budget"
    assert wm._UA_MESH[0][1].shape == _display(0.5)[0].shape, "kept the old one"


@pytest.mark.skipif("fork" not in __import__("multiprocessing").get_all_start_methods(),
                    reason="the pool only exists where fork does")
def test_the_pool_workers_inherit_frame_zeros_mesh(delaunays, tmp_path,
                                                   monkeypatch):
    import weather_maps as wm
    monkeypatch.setenv("FROSTBYTE_FRAME_WORKERS", "2")
    monkeypatch.setattr(wm, "_available_mb", lambda: 64000.0)
    gx, gy = _display()
    state = {}

    def set_hour(h):
        state["h"] = h

    def dispatch():
        assert wm._interp_upper_to_grid_work(_upper(state["h"]), gx, gy)
        # how many triangulations this process has built, in the file's name
        name = f"f{state['h']:03d}_built{len(delaunays)}.png"
        open(os.path.join(wm.OUTPUT_DIR, name), "wb").write(b"png")

    wm._keep_frame_caches(False)            # render_hours turns it on itself
    made = wm.render_hours([0, 3, 6], set_hour, dispatch,
                           lambda i: str(tmp_path / f".stage-{i:03d}"))
    assert made == {0: ["f000_built1.png"], 1: ["f003_built1.png"],
                    2: ["f006_built1.png"]}, "a worker triangulated again"
    assert wm._UA_MESH == [] and not wm._UA_MESH_ON, \
        "the range is over and its mesh is still held"


def test_the_terrain_overlay_is_shaded_once_per_box(monkeypatch):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import fb_topo
    reads = []

    def dem(extent):
        reads.append(tuple(extent))
        y, x = np.mgrid[0:120, 0:200]
        return (800 * np.sin(x / 15.0) * np.cos(y / 11.0) + 900).astype("float32")
    monkeypatch.setattr(fb_topo, "get_dem", dem)
    monkeypatch.setattr(fb_topo, "_SHADE_MEMO", {})
    monkeypatch.setattr(fb_topo, "KEEP_SHADE", True)     # inside a range

    def draw(extent):
        fig = plt.figure(figsize=(4, 3), dpi=80)
        ax = fig.add_axes([0, 0, 1, 1], projection=ccrs.PlateCarree())
        ax.set_extent(extent, crs=ccrs.PlateCarree())
        im = fb_topo.draw_terrain_shading(ax)
        b = io.BytesIO()
        fig.savefig(b, format="png")
        plt.close(fig)
        return im, b.getvalue()

    box = [-110, -100, 35, 42]
    im1, first = draw(box)
    _im2, second = draw(box)
    assert im1 is not None and len(reads) == 1, "the next frame re-read the DEM"
    assert first == second
    draw([-90, -80, 30, 36])
    assert len(reads) == 2, "another box is another overlay"

    import weather_maps as wm
    wm._keep_frame_caches(False)            # the range ends
    assert fb_topo._SHADE_MEMO == {} and not fb_topo.KEEP_SHADE
    draw([-90, -80, 30, 36])
    draw([-90, -80, 30, 36])
    assert len(reads) == 4, "a chart outside a range kept its overlay"
    assert fb_topo._SHADE_MEMO == {}
