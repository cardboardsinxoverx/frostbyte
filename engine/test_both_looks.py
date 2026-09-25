"""Both looks, one render — the ENGINE half.

The GUI's "Saved look" dropdown does not render anything. It picks which of
two files already on disk is put in front of the reader (frostbyte_gui.
look_path), and the file it picks has to BE there. For the whole-figure
specialty products it was; for the map family -- every chart on the
Mesoanalysis Charts page, analysis and forecast alike -- it was not, because
nothing recorded the header and so nothing could swap it. The dropdown sat
above a page whose products it could not change, and Minimal opened the
broadcast plate.

What is covered here is the part no GUI test can see: a map saved through
either route comes out as TWO files, the second one wearing the look the app
itself draws in -- slim header row, no plate, and none of the anti-tamper
furniture, which exists to protect a file that LEAVES the app.

Evan, 2026-09-20, of a Minimal save that opened the plate: "this was a REALLY
simple ask"; and of the first twin that was only half-minimal: "it shouldnt
have the anti tamper background on the minimal version".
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

import numpy as np
import pytest

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt                                  # noqa: E402
import cartopy.crs as ccrs                                       # noqa: E402

import fb_banner                                                 # noqa: E402
import weather_maps as wm                                        # noqa: E402

ACCENT = (0, 191, 255)          # fb_banner.GLASS_ACCENT, the plate's cyan


@pytest.fixture(autouse=True)
def both_looks_on():
    """FB_BOTH_LOOKS, which is OFF by default since 2026-09-20.

    A run makes the look that was asked for and nothing else -- the GUI puts
    FB_LITE on the child for Minimal (Evan: "it should only be making what
    I'm requesting"). The machinery below is what the flag turns on for a job
    that genuinely wants both looks out of one fetch, and it is covered here
    so it still works the day something asks."""
    was = fb_banner._BOTH
    fb_banner._BOTH = True
    fb_banner.install_dual_save()
    try:
        yield
    finally:
        fb_banner._BOTH = was


@pytest.fixture
def chart(tmp_path):
    """A real map figure, laid out the way the products lay theirs out, with
    a FrostByte header on it. Returns (fig, ax, out_path)."""
    fig = plt.figure(figsize=(18, 11), facecolor=wm.FIG_BG_COLOR)
    ax = fig.add_axes([0.08, 0.16, 0.86, 0.75], projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66, 23, 50], crs=ccrs.PlateCarree())
    ax.imshow(np.zeros((20, 40)) + 0.5, extent=[-125, -66, 23, 50],
              origin="lower", transform=ccrs.PlateCarree(), cmap="RdBu_r",
              vmin=0, vmax=1)
    wm.FORECAST_HOUR = 198
    fb_banner.set_stamp("GFS RUN 06Z")
    wm.draw_glass_map_header(
        fig, "GFS 0.25° F198 Forecast — CONUS: 500-hPa Relative "
             "Vorticity and Heights", "28 September 2026 06:00Z",
        x0=0.08, width=0.86, ax=ax)
    try:
        yield fig, ax, str(tmp_path / "fcst_gfs_vorticity_f198_500mb.png")
    finally:
        plt.close(fig)
        wm.FORECAST_HOUR = 0


def _px(path):
    from PIL import Image
    return np.asarray(Image.open(path).convert("RGB")).astype(int)


def _accent_rows(path, rows=120):
    """How much of the top strip is the plate's cyan. The broadcast bar is a
    solid band of it across the whole width; the minimal row is type."""
    a = _px(path)[:rows]
    near = (np.abs(a - np.array(ACCENT)).sum(axis=2) < 120)
    return near.mean()


def _margin_grain(path):
    """Pixel-to-pixel variation in a corner of the background, where nothing
    is drawn. The anti-tamper texture is a gradient, a grain and tiled
    micro-text; without it the corner is one flat colour."""
    a = _px(path)
    h, w = a.shape[:2]
    block = a[int(h * 0.88):int(h * 0.98), int(w * 0.02):int(w * 0.20)]
    # WITHIN each channel, not across them: a flat colour whose three channels
    # differ (the background is #171b26) has a healthy std over the lot of
    # them and no variation at all, which is the thing being measured.
    return float(block.reshape(-1, 3).std(axis=0).mean())


def _save_to_path(fig, out_path):
    """The route the whole-figure products take: savefig straight to a name."""
    fig.savefig(out_path, dpi=100, facecolor=fig.get_facecolor())
    if callable(wm.POST_SAVE_HOOK):
        wm.POST_SAVE_HOOK(out_path)


def _save_through_buffer(fig, out_path):
    """The route the MAP family takes: render into memory, write the bytes,
    then run the post-save hook (weather_maps.run_upper_air_pipeline and the
    jet charts do exactly this, and never touch save_map_buf)."""
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor=fig.get_facecolor())
    with open(out_path, "wb") as f:
        f.write(buf.getbuffer())
    if callable(wm.POST_SAVE_HOOK):
        wm.POST_SAVE_HOOK(out_path)


@pytest.mark.parametrize("save", [_save_to_path, _save_through_buffer],
                         ids=["by-name", "through-a-buffer"])
def test_a_saved_map_leaves_both_looks_on_disk(chart, save):
    """The plate keeps the name the product chose -- every watcher, rota, deck
    and scan already reads it -- and the minimal twin lands beside it."""
    fig, _ax, out = chart
    save(fig, out)
    twin = fb_banner.twin_path(out)
    assert os.path.exists(out), "the product itself"
    assert os.path.exists(twin), \
        f"no minimal twin beside {os.path.basename(out)} -- " \
        "'Saved look: Minimal' has nothing to open"


def test_the_twin_is_the_look_the_app_draws_in(chart):
    """No broadcast plate: a slim row of type where the bar was."""
    fig, _ax, out = chart
    _save_through_buffer(fig, out)
    twin = fb_banner.twin_path(out)
    assert _accent_rows(out) > 0.30, "the plate's cyan bar is missing"
    assert _accent_rows(twin) < 0.02, \
        "the twin is wearing the broadcast plate"


def test_the_twin_carries_no_anti_tamper_furniture(chart):
    """Evan, 2026-09-20: "it shouldnt have the anti tamper background on the
    minimal version". The texture and the ghost watermark protect a file that
    LEAVES the app; the minimal look is the chart as the app draws it, and
    that has neither."""
    fig, _ax, out = chart
    _save_through_buffer(fig, out)
    twin = fb_banner.twin_path(out)
    assert _margin_grain(out) > 1.0, \
        "the plate lost its tamper-evident texture"
    assert _margin_grain(twin) < 0.3, \
        "the minimal twin came out textured"


def test_the_twin_is_georeferenced_from_its_own_layout(chart):
    """The two looks pay for their header out of the layout, so they do not
    put the map in the same place. A click on the twin read against the
    plate's georeference lands somewhere the reader did not click."""
    fig, _ax, out = chart
    _save_through_buffer(fig, out)
    twin = fb_banner.twin_path(out)
    assert os.path.exists(twin + ".geo.json"), "the twin cannot be clicked"
    plate_geo = json.load(open(out + ".geo.json"))
    twin_geo = json.load(open(twin + ".geo.json"))
    assert plate_geo["extent"] == twin_geo["extent"], "same map, same corners"
    assert twin_geo["axes_px"][1] < plate_geo["axes_px"][1], \
        "the minimal look hands the header strip back to the map"


def test_a_figure_that_saves_twice_gets_the_same_product_twice(chart):
    """The swap has to be invisible to the code around it. It lifts the
    header, redraws the other one, reclaims or shrinks the map to suit -- and
    then has to hand all of that back, or a product that saves again comes out
    different from the one it just saved."""
    fig, _ax, out = chart
    again = out.replace(".png", "_again.png")
    _save_through_buffer(fig, out)
    _save_through_buffer(fig, again)
    assert open(out, "rb").read() == open(again, "rb").read(), \
        "the twin save left the figure changed"


def test_a_minimal_render_writes_one_file(chart, monkeypatch):
    """FB_LITE renders the minimal look under the product's own name (the
    pane lanes, fb_figcapture). There is no other look to write, and a twin
    would only be the same picture again."""
    fig, _ax, out = chart
    monkeypatch.setattr(fb_banner, "LITE", True)
    _save_through_buffer(fig, out)
    assert not os.path.exists(fb_banner.twin_path(out))


def test_the_twin_is_not_announced_as_a_second_product(chart, capsys):
    """One run, one product, one 'Saved:' line. The GUI collects products off
    those lines, and a deck that shows the same chart twice -- once in each
    look -- is the dropdown doing nothing, loudly."""
    fig, _ax, out = chart
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100, facecolor=fig.get_facecolor())
    buf.seek(0)
    capsys.readouterr()
    wm.save_map_buf(buf, out)
    lines = [ln for ln in capsys.readouterr().out.splitlines()
             if "Saved:" in ln]
    assert len(lines) == 1, lines
    assert fb_banner.MIN_SUFFIX + ".png" not in lines[0]
    assert os.path.exists(fb_banner.twin_path(out)), "...but it is on disk"
