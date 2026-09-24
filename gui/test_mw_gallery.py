"""The microwave floater is NRL's pass gallery, not a loop.

Passive microwave is a handful of passes from different satellites, hours
apart, each on its own swath. Evan: "it shouldn't be showing animated
images... I've never seen anyone else do it like that." The Navy's Tropical
Cyclone Web (science.nrlmry.navy.mil/geoips/tcweb) shows them as a
newest-first gallery of stills; click one and it opens large with ◄ ► and a
strip of the others. sector_map.PassPanel is that page, and the player bar
drops its transport while it is up.

No network: the passes are synthetic and handed in the way the fetch hands
them (one player frame holding a _MwPassSet).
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
import datetime as dt
import io
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np                                        # noqa: E402
from PIL import Image                                     # noqa: E402
from PyQt6.QtCore import QEvent, Qt                       # noqa: E402
from PyQt6.QtGui import QImage, QKeyEvent                 # noqa: E402
from PyQt6.QtWidgets import QApplication, QFileDialog     # noqa: E402

import sector_map as SM                                   # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_BIRD = "Passive Microwave (NRL TC)"
_SATS = {_BIRD: {"pos": "LEO polar orbiters", "prods": {"89H": "89 GHz H"},
                 "sectors": {"Storm Floater (microwave)": "tcweb_floater"}}}

_kept = []          # dialogs outlive their test; Qt deletes them at exit


def _settle(n=10):
    for _ in range(n):
        app.processEvents()


def _dialog(w=1500, h=1100):
    d = SM.SatSectorMapDialog(None, _SATS, _BIRD)
    d.resize(w, h)
    d.show()
    _settle()
    _kept.append(d)
    return d


def _passes(n=5, url_base="u"):
    """n passes, newest first, each a real PNG so the viewer can decode it."""
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    out = []
    for i in range(n):
        arr = np.full((180, 160, 3), 40 * i % 255, np.uint8)
        buf = io.BytesIO()
        Image.fromarray(arr).save(buf, "PNG")
        when = now - dt.timedelta(hours=2 + 4 * i)
        out.append({"url": f"{url_base}{i}", "raw": buf.getvalue(),
                    "thumb": SM._qimage_from_array(arr),
                    "platform": "GPM" if i % 2 else "wsfm",
                    "sensor": "gmi" if i % 2 else "mwi", "product": "89H",
                    "when": when, "ts": when.strftime("%Y-%m-%d %H:%M UTC"),
                    "coverage": 90.0})
    return SM._MwPassSet(out, "ep172026", "89H")


def _land(d, passes):
    """Deliver `passes` through the player exactly as a fetch would."""
    d._imagery_init()
    d._on_imagery_ready([([(d._mw_panel, passes)], "")], "", d._img_token)
    _settle()


def _key(d, k):
    d.view.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, k,
                                   Qt.KeyboardModifier.NoModifier))
    _settle()


def test_the_player_bar_has_nothing_to_play_on_the_pass_page():
    d = _dialog()
    bar = d.player_bar
    assert d._mw_panel is not None
    for w in (bar.btn_play, bar.btn_prev, bar.btn_next, bar.scrubber,
              bar.lbl_fps, bar.btn_mode):
        assert w.isHidden(), w
    assert not bar.act_save_gif.isVisible() and not bar.act_save_mp4.isVisible()
    assert bar.act_save_frame.text() == "This pass (PNG)"
    assert "Click a pass" in d.readout.text()
    # ...and a page with a loop gets every one of them back.
    bar.set_still_mode(False)
    assert not bar.btn_play.isHidden() and bar.act_save_gif.isVisible()


def test_passes_land_as_one_still_frame_and_a_newest_first_gallery():
    d = _dialog()
    _land(d, _passes(5))
    panel = d._mw_panel
    assert len(d._anim_frames) == 1, "the passes are a page, not a loop"
    assert panel._sel is None
    cards = [it for it in panel._items if isinstance(it, SM._PassTile)]
    assert [c._idx for c in cards] == [0, 1, 2, 3, 4]
    # Left to right, top to bottom: the newest pass is the top-left card.
    assert cards[0].rect().x() < cards[1].rect().x()
    assert "5 passes, newest first" in d.preview_cap.text()
    assert d.player_bar.frame_label.text() == "5 passes"


def test_a_card_opens_its_pass_and_the_keys_walk_the_strip():
    d = _dialog()
    _land(d, _passes(5))
    panel = d._mw_panel
    cards = [it for it in panel._items if isinstance(it, SM._PassTile)]
    cards[2].activate()
    _settle()
    assert panel._sel == 2
    assert "pass 3 of 5" in d.preview_cap.text()
    assert d.player_bar.frame_label.text() == "Pass 3 / 5"
    # The open pass is on the canvas at full size, scaled down.
    big = [it for it in panel._items
           if isinstance(it, SM.QGraphicsPixmapItem)]
    assert big and big[0].pixmap().width() == 160
    _key(d, Qt.Key.Key_Right)
    assert panel._sel == 3
    _key(d, Qt.Key.Key_Left)
    _key(d, Qt.Key.Key_Left)
    assert panel._sel == 1
    _key(d, Qt.Key.Key_End)
    assert panel._sel == 4
    _key(d, Qt.Key.Key_Escape)
    assert panel._sel is None, "Esc goes back to the gallery"


def test_the_newest_pass_has_no_newer_arrow():
    d = _dialog()
    _land(d, _passes(3))
    d._mw_panel.open(0)
    _settle()
    arrows = {b._tip.split()[0]: b._enabled for b in d._mw_panel._items
              if isinstance(b, SM._PassButton) and "pass" in b._tip}
    assert arrows == {"Newer": False, "Older": True}


def test_a_refresh_keeps_the_pass_being_read():
    """The five-minute refresh can put a new pass on the front; whoever was
    reading a pass stays on that pass rather than on its old index."""
    d = _dialog()
    old = _passes(4)
    _land(d, old)
    d._mw_panel.open(1)
    url = d._mw_panel._sel_url
    fresh = _passes(1, url_base="new") + list(old)
    _land(d, SM._MwPassSet(fresh, "ep172026", "89H"))
    assert d._mw_panel._sel == 2 and d._mw_panel._sel_url == url


def test_the_canvas_takes_the_panes_shape():
    """A wide pane gets more columns, not a smaller gallery."""
    d = _dialog(1900, 900)
    panel = d._mw_panel
    vp = d.view.viewport().size()
    assert abs(panel.W / panel.H - vp.width() / vp.height()) < 0.05
    assert panel.COLS > SM.PassPanel.COLS


def test_save_writes_the_pass_itself(tmp_path, monkeypatch):
    d = _dialog()
    _land(d, _passes(3))
    d._mw_panel.open(1)
    out = str(tmp_path / "pass.png")
    monkeypatch.setattr(QFileDialog, "getSaveFileName",
                        staticmethod(lambda *a, **k: (out, "")))
    d.player_bar.act_save_frame.trigger()
    _settle()
    img = QImage(out)
    assert (img.width(), img.height()) == (160, 180), "NRL's size, not a grab"
