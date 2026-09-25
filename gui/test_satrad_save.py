"""What leaves the Satellite & Radar map, and what rides along with it.

TWO RULES, ONE CONTROL.

1. GENERATE IS ON THE MAP, NOT ON THE RAIL. There used to be two ways to
   end up with a file from these pages -- the rail's accent Generate
   button, which renders the product properly and files it, and the player
   bar's ⤓ menu, which keeps what is on the screen -- three feet apart,
   with nothing about either one saying which was which. They answer the
   same question at two qualities, so they are one menu now: Generate at
   the top, the quick saves under it. The rail keeps every dial that
   DESCRIBES the product; the trigger sits on the picture it renders.

   The globe reaches the same render through its own 💾 Save menu (Save's
   Screenshot choice sits beside Full-res product/animation there — see
   SatRadGlobePanel._fill_save_menu in frostbyte_gui.py), for the reason it
   carries its own 🗺 door too: the globe and the flat picker take turns
   fronting these pages, and a Generate that only existed on the picker
   would vanish for anyone working the globe.

2. A SAVED FRAME IS THE FRAME ON THE SCREEN. The save used to reach past
   the scene for the QImage the fetch handed in -- imagery and nothing
   else. No bird, no channel, no minute, no degrees down the margins: a
   loop mailed to somebody else arrived as an anonymous animation of
   clouds. It renders the panel's own rectangle out of the scene now, so
   the graticule and the data bar come with it, and the aiming furniture
   (the sector boxes) does not.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                            # noqa: E402
from PyQt6.QtGui import QColor, QImage                   # noqa: E402
from PyQt6.QtWidgets import QApplication                 # noqa: E402

import sector_map                                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Sector labels -> the keys sector_map AST-extracts out of sat.py, exactly
# as test_map_hover builds them: the extents are the real ones.
_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
}}}

_STRIP = ("GOES-West (GOES-18) · Sandwich (GeoColor + Clean IR)",
          "2026-09-09 16:10 UTC", "1.3 km")

_kept = []          # panels outlive their test; Qt deletes them at exit


@pytest.fixture(autouse=True)
def _no_cartopy(monkeypatch):
    """The basemap under the drape is not what these tests are about, and a
    cold cache would render it with cartopy on a background thread."""
    def _fake(path, extent, ppd, lines=False):
        w = max(64, int(round((extent[1] - extent[0]) * ppd)))
        h = max(64, int(round((extent[3] - extent[2]) * ppd)))
        im = QImage(w, h, QImage.Format.Format_ARGB32)
        im.fill(QColor(0, 0, 0, 0) if lines else QColor("#123456"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        im.save(path, "PNG")
        return path
    monkeypatch.setattr(sector_map, "_ensure_basemap_png", _fake)


def _panel():
    p = sector_map.SatSectorMapPanel(None, _SATS, "Test bird")
    p._live = True
    p._pend.clear()
    p._start_imagery = lambda *a, **k: None
    p._show_selected = lambda *a, **k: None
    p._refresh_imagery = lambda *a, **k: None
    _kept.append(p)
    p.show()
    app.processEvents()
    p._imagery_init()
    return p


def _loaded(p, n=3):
    """`n` frames of flat color on the panel's main map, oldest first."""
    maps = [m for m in p._live_map_panels if not m._cancelled]
    assert maps, "the panel built no map to render through"
    mp = maps[0]
    frames = []
    for i in range(n):
        img = QImage(64, 64, QImage.Format.Format_RGB32)
        img.fill(QColor(200 - 20 * i, 40, 40))
        frames.append(([(mp, img)], f"Test bird · 2026-09-09 16:{10 + i} UTC",
                       (_STRIP[0], f"2026-09-09 16:{10 + i} UTC", _STRIP[2])))
    p._anim_frames = frames
    p._anim_idx = 0
    p._show_anim_frame(0)
    return mp


def _cyan_pixels(img, x0, x1, y0, y1):
    """Theme-cyan-ish pixels in a box — the graticule's ink and the bar's."""
    n = 0
    for y in range(max(0, y0), min(img.height(), y1)):
        for x in range(max(0, x0), min(img.width(), x1)):
            c = img.pixelColor(x, y)
            if c.blue() > 120 and c.green() > 120 and c.red() < 120:
                n += 1
    return n


# --- rule 2: the furniture rides along -------------------------------------
def test_a_rendered_frame_carries_the_data_bar_and_the_degrees():
    """The two things a bare drape cannot say: what this is, and where."""
    p = _panel()
    mp = _loaded(p)
    img = p._render_panel(mp)
    assert img is not None
    # The panel's own grid, or the save ceiling, but always its shape.
    assert img.width() <= int(mp.width)
    scale = img.width() / float(mp.width)
    assert abs(img.height() - mp.height * scale) <= 2

    # The data bar owns the foot of the frame: a black band with the theme
    # cyan rule and one monospace line in it.
    bar_top = img.height() - int(mp._BAR_H * scale)
    assert _cyan_pixels(img, 0, img.width(), bar_top, img.height()) > 30, \
        "no data bar along the foot of the saved frame"

    # ...and the degrees are set in BOTH latitude margins, which is the half
    # of the graticule a reader locates the picture with.
    gut = int(44 * scale) + 2
    assert _cyan_pixels(img, 2, gut, 0, bar_top) > 10, "no left-margin degrees"
    assert _cyan_pixels(img, img.width() - gut, img.width() - 2, 0, bar_top) \
        > 10, "no right-margin degrees"


def _diff_box(a, b):
    """The bounding box of where two same-size renders differ, or None."""
    x0 = y0 = None
    x1 = y1 = -1
    for y in range(a.height()):
        for x in range(0, a.width(), 2):        # every other column is plenty
            if a.pixel(x, y) != b.pixel(x, y):
                if x0 is None or x < x0:
                    x0 = x
                if y0 is None or y < y0:
                    y0 = y
                x1, y1 = max(x1, x), max(y1, y)
    return None if x0 is None else (x0, y0, x1, y1)


# --- the FrostByte mark ----------------------------------------------------
def test_a_saved_frame_is_signed():
    """A frame that leaves the app carries the mark. The rendered products
    stamp it through sat._frost_title_header; the panels had nothing, so a
    PNG saved off the map -- or every frame of a GIF or an MP4 -- went out
    unsigned."""
    p = _panel()
    mp = _loaded(p)
    assert mp._wm_item is not None, "the panel drew no watermark"
    signed = p._render_panel(mp)
    mp.clear_watermark()
    bare = p._render_panel(mp)
    box = _diff_box(signed, bare)
    assert box is not None, "the mark is on the panel but not in the render"

    # ...in the corner the simple-look render puts it in (sat.save_product):
    # the bottom LEFT is where the provider attribution and the GLM
    # strike-time stamps land.
    x0, y0, x1, y1 = box
    assert x0 > signed.width() * 0.5, box
    assert y0 > signed.height() * 0.5, box
    # and clear of the data bar, which lands in the same corner
    scale = signed.width() / float(mp.width)
    assert y1 < signed.height() - mp._BAR_H * scale, box


def test_every_frame_of_a_loop_is_signed():
    """The mark is scene furniture, so it rides the walk the GIF and MP4
    writers make rather than being stamped per frame -- which is what gets it
    onto every sector of every bird with no call site each."""
    p = _panel()
    mp = _loaded(p, n=4)
    got = list(p._iter_save_images(mp, range(4)))
    assert len(got) == 4
    mp.clear_watermark()
    bare = p._render_panel(mp)
    for i, img in enumerate(got):
        assert _diff_box(img, bare) is not None, f"frame {i} went out unsigned"


def test_the_fallback_save_is_signed_and_labelled_too():
    """The one save that cannot render the scene: a rebuild has taken the
    panels, so no rectangle left matches the frames the player is holding.
    It used to hand back the bare drape -- weather with no bird, no channel,
    no minute and no mark -- which is exactly what the save was changed to
    stop writing."""
    p = _panel()
    mp = _loaded(p)
    mp._cancelled = True                    # the scene went out from under it
    assert p._save_panel() is None, "this test is not exercising the fallback"
    got = p._frame_images()
    assert got, "the fallback wrote nothing"
    img = got[0]

    # NOT the frame the player is still showing -- a copy.
    assert img is not p._anim_frames[0][0][0][1]

    # the bar along the foot...
    bar_top = img.height() - sector_map._STAMP_BAR_MAX - 2
    assert _cyan_pixels(img, 0, img.width(), bar_top, img.height()) > 30, \
        "the fallback frame went out with no data bar"
    # ...and the mark stamped into the raster, over on the right
    plain = QImage(img.width(), img.height(), QImage.Format.Format_RGB32)
    plain.fill(QColor(200, 40, 40))         # _loaded's own fill, unstamped
    box = _diff_box(img, plain)
    assert box is not None, "nothing was stamped onto the fallback frame"
    assert box[2] > img.width() * 0.5, box


def test_the_degrees_step_around_the_mark():
    """Every latitude is labelled on BOTH margins, so the copy that would be
    set half under the emblem is dropped and nothing is lost."""
    p = _panel()
    mp = _loaded(p)
    wm = mp._wm_rect()
    assert wm is not None
    img = p._render_panel(mp)
    scale = img.width() / float(mp.width)
    # the emblem's own band on the right margin carries no cyan numbers
    gut = int(44 * scale) + 2
    top = int((wm.top() - mp.y0) * scale)
    bot = int((wm.bottom() - mp.y0) * scale)
    assert _cyan_pixels(img, img.width() - gut, img.width() - 2, top, bot)         <= 2, "a number was set over the mark"
    # ...and the left margin still has them, so no latitude went missing
    assert _cyan_pixels(img, 2, gut, 0, img.height()) > 10


def test_the_aiming_furniture_stays_behind():
    """Sector boxes are how you PICK a view, not part of the view — and the
    save must put back whatever visibility they had."""
    p = _panel()
    mp = _loaded(p)
    boxes = [it for it in p.scene.items()
             if isinstance(it, p._HOVER_HIDEABLE)]
    assert boxes, "the test bird drew no sector boxes"
    for b in boxes:
        b.setVisible(True)
    hidden = p._aiming_items()
    assert set(hidden) == set(boxes)
    assert not any(b.isVisible() for b in boxes)
    for b in hidden:
        b.setVisible(True)
    # _render_panel does the hide/restore itself.
    p._render_panel(mp)
    assert all(b.isVisible() for b in boxes), "boxes left hidden after a save"


def test_the_save_walks_every_frame_one_at_a_time():
    """Every frame gets its own render, at one size — the loop writers align
    on the first frame's grid and drop anything off it."""
    p = _panel()
    mp = _loaded(p, n=4)
    got = list(p._iter_save_images(mp, range(4)))
    assert len(got) == 4
    assert len({(im.width(), im.height()) for im in got}) == 1, \
        "the frames are not one size"

    # ...and they are four DIFFERENT pictures, not the same one four times.
    mid = (got[0].width() // 2, got[0].height() // 4)
    reds = {im.pixelColor(*mid).red() for im in got}
    assert len(reds) == 4, "the walk did not repaint between renders"


def test_a_save_writes_the_furniture_to_disk(tmp_path, monkeypatch):
    """End to end through the menu handler: PNG and GIF, with the bar on —
    and the frame the reader was on back on the map afterwards."""
    from PIL import Image
    p = _panel()
    mp = _loaded(p, n=3)
    p._anim_idx = 1
    p._show_anim_frame(1)
    mine = p._anim_frames[1][0][0][1]
    png = tmp_path / "frame.png"
    gif = tmp_path / "loop.gif"
    paths = iter([str(png), str(gif)])
    monkeypatch.setattr(sector_map.QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (next(paths), "")))

    p._on_player_save_requested("frame")
    assert png.exists()
    shot = QImage(str(png))
    assert not shot.isNull()
    assert _cyan_pixels(shot, 0, shot.width(),
                        int(shot.height() * 0.97), shot.height()) > 20
    assert mp._img_qimg is mine, "the save left the map on somebody else's frame"

    p._on_player_save_requested("gif")
    assert gif.exists()
    with Image.open(gif) as im:
        assert getattr(im, "n_frames", 1) == 3
    # The walk ends on the newest frame; the reader's own comes back.
    assert p._anim_idx == 1
    assert mp._img_qimg is mine, "the loop save left the map somewhere else"


def test_the_writers_take_one_frame_at_a_time(tmp_path):
    """A generator, not a list: 96 frames of a drilled-in sector rendered
    up front is half a gigabyte of QImage for a file that is a few MB."""
    def _frames():
        for k in range(3):
            im = QImage(32, 32, QImage.Format.Format_RGB32)
            im.fill(QColor(10 * k, 20, 30))
            yield im

    out = tmp_path / "gen.gif"
    sector_map._write_gif(_frames(), str(out), 200)
    assert out.exists() and out.stat().st_size > 0

    exe = sector_map._ffmpeg_exe()
    if not exe:
        pytest.skip("no ffmpeg here")
    mp4 = tmp_path / "gen.mp4"
    sector_map._write_mp4(_frames(), str(mp4), 200, exe)
    assert mp4.exists() and mp4.stat().st_size > 0


# --- rule 1: one control ----------------------------------------------------
def test_the_player_menu_carries_generate_when_the_owner_offers_one():
    p = _panel()
    bar = p.player_bar
    assert bar.act_generate is None, "a bare panel invented a Generate"
    assert "⤓" in bar.btn_save.text()

    fired = []
    p.enable_generate(lambda: fired.append(1), "Generate the animation…",
                      "tip")
    assert bar.act_generate is not None
    # First on the menu, above the three quick saves it is the expensive
    # sibling of.
    texts = [a.text() for a in bar._save_menu.actions() if not a.isSeparator()]
    assert texts[0] == "Generate the animation…"
    assert "This frame (PNG)" in texts
    assert "Generate" in bar.btn_save.text()

    bar.act_generate.trigger()
    assert fired == [1], "the menu item did not reach the owner"

    # Idempotent: re-wording it does not grow a second item.
    p.enable_generate(lambda: fired.append(2), "Generate the full product…")
    assert bar.act_generate.text() == "Generate the full product…"
    assert len([a for a in bar._save_menu.actions()
                if not a.isSeparator()]) == len(texts)
