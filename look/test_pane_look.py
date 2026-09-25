"""The pane look: a chart drawn to be read inside the Charts page (fb_pane).

Evan, 2026-09-19: "the image quality of viewing the analysis and forecast maps
on here is low quality. its hard to read the town names ... i dont know if you
could take the finished products resolution and cram it into this smaller
space in the GUI and expect good quality". And then: "i want to keep the big
size for the rendered or saved product though."

Measured that day: a product is 18 inches at 200 dpi with ten-point town
names; the page's pane is about 1600 x 630, a frame is fit by HEIGHT, and a
third of a frame is matte and furniture -- so the map landed 842 px wide, a
3.7x reduction, and a name came out under 8 px tall, by way of a 1600 px JPEG
with its color halved that the canvas then shrank again.

What this pins, engine tier, nothing rendered and no network:
  * the look is OFF unless FB_PANE says so: a product is never touched;
  * ON, every plate is laid out on 0.7 of its inches at a resolution that puts
    about 2200 px across, by key_plate itself, so the regional adapters get it
    without knowing -- and the three charts whose furniture is a table in
    inches keep the product's plate;
  * the header, the one type sized from the figure's WIDTH, keeps pace;
  * barbs are halved, staggered;
  * the dead matte goes, on all four sides and between the bands, and the
    georeference is carried across it in both axes;
  * a frame says what it is in its own sidecar, and fb_model_web reads it;
  * the page's proxies keep their full color resolution.
test_fan_rota.py and test_codmodels_host.py have the launcher's half: the
lanes that ask for the look, and Save rendering the hour again at full size.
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

import numpy as np
import pytest
from PIL import Image

import fb_pane


@pytest.fixture
def pane_on(monkeypatch):
    monkeypatch.setattr(fb_pane, "ON", True)


def test_a_product_never_sees_the_look(monkeypatch):
    monkeypatch.delenv("FB_PANE", raising=False)
    monkeypatch.setattr(fb_pane, "ON", False)
    assert fb_pane.plate(18.0, 11.0) == (18.0, 11.0)
    assert fb_pane.dpi(200) == 200
    assert fb_pane.type_boost() == 1.0
    import weather_maps as wm
    # this process was not started by a Charts-page lane
    assert wm.SFC_FIG_IN == (18.0, 11.0) and wm.FIG_DPI == wm.FIG_DPI // 1
    size, _rect = wm.key_plate(wm.EXTENT, figsize=(17.0, 11.0))
    assert size[0] == 17.0


def test_the_plate_loses_its_inches_and_keeps_its_pixels(pane_on):
    w, h = fb_pane.plate(18.0, 11.0)
    assert (round(w, 3), round(h, 3)) == (12.6, 7.7)
    # about 2200 px across an 18-inch product's worth of plate
    assert abs(fb_pane.dpi(200) * w - fb_pane.PX) <= w
    assert abs(fb_pane.type_boost() - 1 / 0.7) < 1e-9


def test_key_plate_draws_every_callers_plate_in_the_look(pane_on):
    """The regional adapters hand key_plate their PRODUCT size (17 x 11) and
    build their figure from what comes back, so scaling it here is what gives
    every region the look with no adapter knowing about it."""
    import weather_maps as wm
    size, rect = wm.key_plate(wm.EXTENT, figsize=(17.0, 11.0))
    assert abs(size[0] - 17.0 * fb_pane.SCALE) < 1e-9
    assert 0 < rect[3] < 1
    # the three charts whose furniture is a table or a list in INCHES
    size, _rect = wm.key_plate(wm.EXTENT, figsize=(18.0, 11.0), pane=False)
    assert size[0] == 18.0
    import inspect
    for fn in (wm.generate_wwa_map,):
        assert "pane=False" in inspect.getsource(fn)


def test_the_key_band_still_gets_its_inches(pane_on):
    """The band under the map is type-driven and measured in inches. On a
    smaller plate it is a larger share of the height, and key_plate has to
    make the room on the TRUE size or the key sits on the colorbar."""
    import weather_maps as wm
    (w, h), rect = wm.key_plate(wm.EXTENT, figsize=(18.0, 11.0), rows=3)
    bottom_in = rect[1] * h
    need = wm.KEY_LABEL_IN + wm.key_band_in(3) + wm.KEY_GAP_IN
    assert bottom_in + 1e-6 >= wm.CB_TOP_FRAC * h + need - 0.5, \
        "no room was made for a three-row key on the pane plate"


def test_the_header_keeps_pace_with_the_rest_of_the_type(pane_on):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_banner
    fig = plt.figure(figsize=fb_pane.plate(18.0, 11.0))
    try:
        fb_banner.draw_lite_banner(fig, "Title", "", 0.08, 0.94)
        sizes = sorted(t.get_fontsize() for t in fig.texts)
        # 0.72 x 12.6 in would be 9 pt, the only small print left on the
        # plate; boosted, it is the size the 18-inch product's header is
        assert abs(sizes[-1] - 0.72 * 18.0) < 1e-6, sizes
    finally:
        plt.close(fig)


class _Barbs:
    """As much of matplotlib's Barbs as barb_style touches."""
    def __init__(self, x, y):
        self.x, self.y = np.ravel(x), np.ravel(y)
        self.u = np.ma.asarray(np.ones(self.x.size))
        self.v = np.ma.asarray(np.ones(self.x.size))

    def set_UVC(self, u, v):
        self.u, self.v = u, v

    def set_path_effects(self, _pe):
        pass


def test_barbs_are_halved_and_staggered(pane_on):
    import weather_maps as wm
    gx, gy = np.meshgrid(np.arange(-120, -70, 5.0), np.arange(25, 50, 5.0))
    b = wm.barb_style(_Barbs(gx, gy))
    kept = ~np.ma.getmaskarray(b.u).reshape(gx.shape)
    assert kept.sum() == gx.size // 2
    # a quincunx: no two kept barbs side by side, none stacked
    assert not (kept[:, 1:] & kept[:, :-1]).any()
    assert not (kept[1:, :] & kept[:-1, :]).any()
    # points that are not on a lattice (a projected grid, a station plot)
    rng = np.random.default_rng(3)
    b = wm.barb_style(_Barbs(rng.uniform(-120, -70, 40), rng.uniform(25, 50, 40)))
    assert (~np.ma.getmaskarray(b.u)).sum() == 20


def test_barbs_are_left_alone_on_a_product(monkeypatch):
    monkeypatch.setattr(fb_pane, "ON", False)
    import weather_maps as wm
    gx, gy = np.meshgrid(np.arange(6.0), np.arange(4.0))
    b = wm.barb_style(_Barbs(gx, gy))
    assert not np.ma.getmaskarray(b.u).any()


def _plate(path, matte=(51, 51, 51)):
    """A saved plate: header, map, key and colorbar on a flat matte, with dead
    bands between them and margins all round. Returns the map's box."""
    W, H = 900, 620
    a = np.zeros((H, W, 3), np.uint8) + np.array(matte, np.uint8)
    a[40:60, 100:800] = (255, 255, 255)           # the header row
    map_box = (100, 110, 800, 410)                # x0, y0, x1, y1
    a[110:410, 100:800] = (20, 160, 60)           # the map
    a[460:500, 100:800] = (34, 42, 53)            # the key band
    a[560:580, 110:790] = (200, 40, 40)           # the colorbar
    Image.fromarray(a).save(path)
    return W, H, map_box


def test_the_dead_matte_goes_and_the_map_is_still_where_the_sidecar_says(
        pane_on, tmp_path, monkeypatch):
    import weather_maps as wm
    monkeypatch.setattr(wm, "FIG_DPI", 100)
    p = str(tmp_path / "plate.png")
    W, H, (x0, y0, x1, y1) = _plate(p)
    monkeypatch.setattr(wm, "_PENDING_GEO", {
        "frac": [x0 / W, 1 - y0 / H, x1 / W, 1 - y1 / H],
        "extent": [-125.0, -66.5, 20.0, 50.0], "proj": "platecarree"})
    wm._crop_sides(p)                              # the hook every engine runs
    im = np.asarray(Image.open(p).convert("RGB"))
    h2, w2 = im.shape[:2]
    pad = round(wm.PANE_PAD_IN * 100)
    assert w2 == (800 - 100) + 2 * pad, "the side margins were not trimmed"
    assert h2 < H - 150, "the dead bands were not closed up"
    # nothing drawn was lost
    for color, n in (((255, 255, 255), 20 * 700), ((20, 160, 60), 300 * 700),
                     ((200, 40, 40), 20 * 680)):
        assert int((im == np.array(color, np.uint8)).all(axis=2).sum()) == n
    # ...and the sidecar's box is the map, to the pixel, in the NEW image
    g = json.load(open(p + ".geo.json"))
    ax = [round(v) for v in g["axes_px"]]
    assert (im[ax[1]:ax[3], ax[0]:ax[2]] == (20, 160, 60)).all()
    assert ax[2] - ax[0] == 700 and ax[3] - ax[1] == 300
    assert (g["image_w"], g["image_h"]) == (w2, h2)
    assert g["look"] == "pane"


def test_a_product_is_not_trimmed_and_does_not_claim_the_look(tmp_path,
                                                              monkeypatch):
    monkeypatch.setattr(fb_pane, "ON", False)
    import weather_maps as wm
    monkeypatch.setattr(wm, "BANNER_THEME", True)   # the product's header
    p = str(tmp_path / "plate.png")
    W, H, (x0, y0, x1, y1) = _plate(p)
    monkeypatch.setattr(wm, "_PENDING_GEO", {
        "frac": [x0 / W, 1 - y0 / H, x1 / W, 1 - y1 / H],
        "extent": [-125.0, -66.5, 20.0, 50.0], "proj": "platecarree"})
    wm._crop_sides(p)
    assert Image.open(p).size == (W, H)
    assert "look" not in json.load(open(p + ".geo.json"))


def test_a_frame_says_what_it_is_and_the_page_host_can_ask(tmp_path):
    import fb_model_web
    frame = tmp_path / "frame_000.png"
    frame.write_bytes(b"\x89PNG")
    assert fb_model_web.look(frame) == "", "no sidecar: the product it always was"
    (tmp_path / "frame_000.png.geo.json").write_text(json.dumps(
        {"axes_px": [1, 2, 3, 4], "extent": [0, 1, 2, 3], "look": "pane"}))
    assert fb_model_web.look(frame) == "pane"
    # the flag rides the copy a fan frame takes of its still's sidecar
    still = tmp_path / "fcst_gfs_mslp_f006.png"
    still.write_bytes(b"\x89PNG")
    (tmp_path / "fcst_gfs_mslp_f006.png.geo.json").write_text(json.dumps(
        {"axes_px": [1, 2, 3, 4], "extent": [0, 1, 2, 3], "look": "pane"}))
    other = tmp_path / "frame_001.png"
    other.write_bytes(b"\x89PNG")
    fb_model_web.adopt_sidecar(still, other, "2026091900")
    assert fb_model_web.look(other) == "pane"


def test_a_proxy_keeps_its_full_color_resolution(tmp_path):
    """Pillow's default halves the chroma both ways, which is exactly what a
    gold town name with a dark halo on a red fill cannot afford."""
    import fb_model_web
    png = tmp_path / "frame_000.png"
    rng = np.random.default_rng(1)
    Image.fromarray(rng.integers(0, 255, (300, 2000, 3), dtype=np.uint8)).save(png)
    out = fb_model_web.make_proxy(str(png))
    with Image.open(out) as im:
        assert im.width == fb_model_web.PROXY_WIDTH
        # (id, h sampling, v sampling, table) per component: all 1x1 is 4:4:4
        assert [c[1:3] for c in im.layer] == [(1, 1)] * 3, im.layer
