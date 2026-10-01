"""fb_watermark's texture: matplotlib's picture, without matplotlib's bill.

WHAT THESE PIN, and why each is worth a test.

THE PIXELS ARE MATPLOTLIB'S. _BgImage replaces AxesImage's resample for the
one image every watermarked product carries, so the check is against the
base class on the SAME instance: same output box, same placement, same
transform, and the same bytes to a truncation flip. The geometry differs
between matplotlib 3.10 (the shipped env) and 3.11 (the dev venv), and a
fractional canvas height is where the two part company, hence the ragged
size. The magnified call is the vector backends' (PDF/SVG embed the texture
at the save dpi).

ANYTHING ELSE IS MATPLOTLIB'S TOO. A canvas smaller than the 720 x 1000
texture is a downsample, where Agg's filter is not a plain bilinear; the
image must hand that back untouched rather than approximate it.

NOTHING DEVICE-SIZED IS FLOAT. That was the whole cost: two float64 RGBA
buffers the size of the saved figure, ~800 MB at 20 x 24 in and dpi=150, on
every product that watermarks. The bound is half of ONE such buffer, which
the old path cannot meet and a rewrite that goes back through float at
device size will not either.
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
import tracemalloc

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt                               # noqa: E402
import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402
from matplotlib.image import AxesImage                        # noqa: E402

import fb_watermark                                           # noqa: E402


@pytest.fixture(autouse=True)
def _full_look(monkeypatch):
    monkeypatch.setattr(fb_watermark, "LITE", False)


def _texture(w_in, h_in, dpi, px=(720, 1000)):
    fig = plt.figure(figsize=(w_in, h_in))
    bgax = fb_watermark.draw_dynamic_background(fig, panels=None, px=px)
    fig.set_dpi(dpi)
    return fig, bgax.images[0], fig.canvas.get_renderer()


@pytest.mark.parametrize("w_in, h_in, dpi, px, mag", [
    (4, 3, 100, (72, 100), 1.0),
    (17.1, 13.33, 137, (720, 1000), 1.0),        # fractional canvas height
    (10, 8, 100, (720, 1000), 150 / 72),         # PDF/SVG at dpi=150
])
def test_texture_matches_matplotlibs_own_resample(w_in, h_in, dpi, px, mag):
    fig, img, r = _texture(w_in, h_in, dpi, px)
    try:
        assert img._device_rgba(mag) is not None, "fast path not taken"
        ours, l, b, t = img.make_image(r, mag)
        ref, rl, rb, rt = AxesImage.make_image(img, r, mag)
        assert ours.shape == ref.shape and ours.dtype == np.uint8
        assert (l, b) == pytest.approx((rl, rb))
        np.testing.assert_allclose(t.get_matrix(), rt.get_matrix())
        d = np.abs(ours.astype(np.int16) - ref.astype(np.int16))
        assert d.max() <= 1
        assert (d > 0).mean() < 0.03
    finally:
        plt.close(fig)


def test_downsampled_texture_is_left_to_matplotlib():
    fig, img, r = _texture(8, 6, 100)            # 800 x 600 < 1000 x 720
    try:
        assert img._device_rgba(1.0) is None
        ours = img.make_image(r, 1.0)[0]
        ref = AxesImage.make_image(img, r, 1.0)[0]
        np.testing.assert_array_equal(ours, ref)
    finally:
        plt.close(fig)


def test_no_device_size_float_buffers():
    fig, img, r = _texture(20, 24, 150)
    try:
        tracemalloc.start()
        try:
            out = img.make_image(r, 1.0)[0]
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert out.shape == (3600, 3000, 4)
        float64_rgba = out.shape[0] * out.shape[1] * 4 * 8
        assert peak < float64_rgba / 2, \
            f"make_image peaked at {peak / 2**20:.0f} MiB"
    finally:
        plt.close(fig)
