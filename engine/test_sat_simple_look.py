"""Where the FrostByte mark stands on the satellite product.

The simple picture IS the satellite product now -- the rail's Style dropdown
is gone and every Generate renders it (see frostbyte_gui._selected_sat_style).
That picture is the one that travels, and its bottom LEFT is its busiest
corner: the provider attribution sits there (a licence term, not decoration)
and the GLM strike-time stamps land there too. So the mark moved to the
bottom right, and the colour scale that runs up that same edge starts above it
rather than through it.

The plate keeps its mark on the left, where its own furniture leaves room.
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
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                  # noqa: E402
import pytest                                                    # noqa: E402

import fb_watermark                                              # noqa: E402
import sat                                                       # noqa: E402


@pytest.fixture
def axes():
    fig, ax = plt.subplots(figsize=(8, 5))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    yield ax
    plt.close(fig)


def _corner_of(box):
    """The (x, y) the watermark was anchored at, in axes fractions."""
    return tuple(float(v) for v in box.xy)


# --- fb_watermark's own corners -------------------------------------------
def test_the_corners_are_where_they_say_they_are(axes):
    left = fb_watermark.draw_map_watermark(axes, corner='bl')
    right = fb_watermark.draw_map_watermark(axes, corner='br')
    if left is None or right is None:
        pytest.skip("watermark art unavailable in this checkout")
    lx, ly = _corner_of(left)
    rx, ry = _corner_of(right)
    assert lx < 0.5 < rx, (lx, rx)
    assert ly == pytest.approx(ry), "the two sat at different heights"
    assert ly < 0.5, "a bottom corner is not at the bottom"


# --- which corner a satellite render picks ---------------------------------
def _stamped(ax, style, monkeypatch):
    """Run the sat-family header's watermark stamp under `style`."""
    monkeypatch.setattr(sat, "_PRODUCT_STYLE", style)
    picked = {}

    def _fake(a, frac=0.10, pad_frac=0.25, corner='bl', **kw):
        picked["corner"] = corner
        picked["frac"] = frac
        return None

    monkeypatch.setattr(fb_watermark, "draw_map_watermark", _fake)
    sat._frost_title_header(ax, "GOES-East CONUS", "2026-09-20 09:00 UTC",
                            databar=False)
    return picked


def test_the_simple_picture_wears_the_mark_on_the_right(axes, monkeypatch):
    assert _stamped(axes, "simple", monkeypatch)["corner"] == "br"
    assert axes._fb_watermark_band > 0, \
        "nothing told the colour scale to clear the emblem"


def test_the_plate_keeps_the_mark_on_the_left(axes, monkeypatch):
    assert _stamped(axes, "tv", monkeypatch)["corner"] == "bl"
    assert axes._fb_watermark_band == 0.0, \
        "the plate's scale hangs under the map; nothing to clear"


def test_the_scale_starts_above_the_emblem(axes, monkeypatch, tmp_path):
    """_bare_scale draws an inset up the inside of the right edge. Under the
    simple look the emblem is in that corner, so the strip's floor has to lift
    by the band the emblem took."""
    monkeypatch.setattr(sat, "_PRODUCT_STYLE", "simple")
    axes._fb_watermark_band = 0.125
    made = {}
    monkeypatch.setattr(sat, "_bare_scale",
                        lambda a, floor=0.0: made.setdefault("floor", floor))
    monkeypatch.setattr(sat, "_bare_rgb_key", lambda a, floor=0.0: 0.0)
    monkeypatch.setattr(sat, "_bare_graticule", lambda a: ((), ()))
    monkeypatch.setattr(sat, "_bare_edge_labels",
                        lambda a, x, y, floor=0.0: None)
    monkeypatch.setattr(sat.fb_databar, "draw_on_axes",
                        lambda *a, **k: 0.04)
    out = str(tmp_path / "plain.png")
    sat.save_bare_image(axes, "ident", "valid", out, required=True)
    assert made.get("floor") == pytest.approx(0.04 + 0.125), made
