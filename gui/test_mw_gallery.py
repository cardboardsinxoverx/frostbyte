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


def test_a_product_switch_clears_the_old_passes_at_once(monkeypatch):
    """Picking another product used to leave the old one's passes on screen
    until the new fetch finished -- about 12 s on NRL -- so the pick looked
    ignored. Only a refresh of the same page keeps it up while it loads."""
    d = _dialog()
    old = _passes(4)
    old.want = ("ep172026", "89H", None, "nrl")
    _land(d, old)
    started = []
    monkeypatch.setattr(d, "_fetch_soon", lambda *a, **k: started.append(a))
    d._storm_sel, d._product_code, d._mw_platform = "ep172026", "89H", None
    d._refresh_mw(force=True)                 # the same page: stays up
    assert d._mw_panel.has_passes()
    d._product_code = "37V"
    d._refresh_mw()
    assert not d._mw_panel.has_passes(), "89H is still standing in for 37V"
    assert "37V" in d._mw_panel._note.text()
    assert len(started) == 2


def test_a_card_is_up_before_its_thumbnail():
    """The cards land as soon as NRL's list does; each says it is loading
    until its thumbnail arrives."""
    d = _dialog()
    ps = _passes(3)
    ps[1] = dict(ps[1], thumb=None, raw=None, pending=True)
    _land(d, ps)
    card = [it for it in d._mw_panel._items
            if isinstance(it, SM._PassTile)][1]
    texts = [c.text() for c in card.childItems()
             if isinstance(c, SM.QGraphicsSimpleTextItem)]
    assert "loading…" in texts


# --- FrostByte's own passes (mw_raw) -------------------------------------
_FB_BIRD = "FrostByte Microwave"
_FB_SATS = dict(_SATS, **{_FB_BIRD: {
    "pos": "LEO polar orbiters · drawn by FrostByte", "prods": {"89": "89"},
    "sectors": {"Storm Floater (microwave)": "fbmw_floater"}}})

_FAKE_ENGINE = r'''
import json, sys
png = sys.argv[sys.argv.index("--fake-png") + 1] if "--fake-png" in sys.argv else None
plan = [{"platform": "noaa-20", "label": "NOAA-20", "time": "2026-09-23T08:40:10"},
        {"platform": "npp", "label": "Suomi-NPP", "time": "2026-09-23T08:21:10"},
        {"platform": "noaa-21", "label": "NOAA-21", "time": "2026-09-23T07:44:40"}]
print("MWPLAN " + json.dumps(plan), flush=True)
print("MWPASS " + json.dumps({"png": PNG, "product": "89", "platform": "noaa-20",
      "platform_label": "NOAA-20", "sensor": "ATMS", "time": "2026-09-23T08:40:40",
      "plan_time": "2026-09-23T08:40:10", "coverage": 1.0}), flush=True)
print("MWSKIP " + json.dumps({"platform": "npp", "time": "2026-09-23T08:21:10",
      "why": "the swath missed the storm"}), flush=True)
print("MWPASS " + json.dumps({"png": PNG2, "product": "89", "platform": "noaa-21",
      "platform_label": "NOAA-21", "sensor": "ATMS", "time": "2026-09-23T07:44:40",
      "plan_time": "2026-09-23T07:44:40", "coverage": 0.4}), flush=True)
print("MWDONE {}", flush=True)
'''


def test_the_frostbyte_bird_fills_the_gallery_from_its_own_engine(
        tmp_path, monkeypatch):
    """The FrostByte bird runs mw_raw.py's build in a child process and
    turns its progress lines into cards: the plan first, each render as it
    lands, a skipped pass dropped -- matched on the PLAN's instant, since a
    cached render can carry one a propagation step away."""
    import importlib.util
    import time as _time
    png, png2 = tmp_path / "pass.png", tmp_path / "pass2.png"
    Image.fromarray(np.full((200, 180, 3), 90, np.uint8)).save(png)
    Image.fromarray(np.full((200, 180, 3), 150, np.uint8)).save(png2)
    script = tmp_path / "fake_mw_raw.py"
    script.write_text(_FAKE_ENGINE.replace("PNG2", repr(str(png2)))
                      .replace("PNG", repr(str(png))))
    real = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util, "find_spec",
        lambda name, *a: (type("S", (), {"origin": str(script)})()
                          if name == "mw_raw" else real(name, *a)))
    d = SM.SatSectorMapDialog(None, _FB_SATS, _FB_BIRD)
    d.resize(1500, 1100)
    d.show()
    _settle()
    _kept.append(d)
    assert d._mw_source == "fb"
    d._storm_sel, d._product_code = "EP172026", "89"
    d._refresh_mw(force=True)
    t0 = _time.monotonic()
    while _time.monotonic() - t0 < 30:
        _settle(2)
        fl = getattr(d, "_img_flight", None)
        if fl and not fl[1].is_alive() and d._mw_panel.has_passes() \
                and not any(p.get("pending") for p in d._mw_panel._passes):
            break
        _time.sleep(0.02)
    _settle()
    ps = d._mw_panel._passes
    assert [p["platform"] for p in ps] == ["NOAA-20", "NOAA-21"], \
        "plan order, the skipped pass gone"
    assert ps[0]["coverage"] == 100.0 and ps[1]["coverage"] == 40.0
    assert "FrostByte · NOAA ATMS" in d.preview_cap.text()
    assert "NRL" not in d.preview_cap.text()
