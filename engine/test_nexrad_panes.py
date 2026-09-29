"""The radar pane's dual / quad view and the reflectivity threshold.

Linked panes (NexradSiteViewer + _NexradLinkedPane): more than one product
of the same site at once, the way Supercell Wx splits its map. What this pins:

1. A linked pane has no clock of its own: it shows its latest scan at or
   before the main pane's time, as the main loop plays or is scrubbed.
2. One zoom for all: a zoom or drag on any pane lands on every other pane
   showing the same shape of frame, and a pane's first frame opens where
   the main pane is looking.
3. The rail's product pick goes to the pane that was clicked, and only
   that pane reloads.
4. Every pane draws the same window (--view-km). The threshold is NOT a
   render: each pane applies its own family's floor to the frames it holds
   (a pixel swap against the frame's layers), and moving it starts no lane.
   HHC and the VWP have no scale to cut.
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

from PyQt6.QtGui import QColor, QPixmap
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G                                       # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
W = G.WeatherLauncherApp


def _png(tmp_path, name, w=100, h=100):
    pm = QPixmap(w, h)
    pm.fill(QColor("#123456"))
    path = str(tmp_path / name)
    assert pm.save(path, "PNG")
    return path


def _iso(hhmm):
    return f"2026-09-21T{hhmm[:2]}:{hhmm[2:]}:00+00:00"


def test_pane_counts_lay_out_and_put_away(tmp_path):
    v = G.NexradSiteViewer()
    v.set_pane_count(4)
    assert v.pane_count() == 4 and len(v._panes) == 3
    spots = [v._grid.getItemPosition(v._grid.indexOf(p.img))[:2]
             for p in v._panes]
    assert spots == [(0, 1), (1, 0), (1, 1)]
    v.pane(2).frames = [(_iso("1100"), _png(tmp_path, "a.png"))]
    v.set_pane_count(2)
    assert v.pane_count() == 2
    assert v._grid.indexOf(v.pane(2).img) < 0
    assert v.pane(2).frames == [], "a pane put away keeps its frames"
    v.set_pane_count(3)                                   # not a layout
    assert v.pane_count() == 1


def test_a_linked_pane_follows_the_main_panes_time(tmp_path):
    v = G.NexradSiteViewer()
    v.set_pane_count(2)
    p = v.pane(1)
    p.begin("N0G", depth=24, sig=("x",))
    p.add_frames([(_iso(t), _png(tmp_path, f"g{t}.png"))
                  for t in ("1058", "1103", "1108")])
    # No main scan yet: the newest.
    assert p.shown.endswith("g1108.png")
    v.add_frames([(_iso(t), _png(tmp_path, f"b{t}.png"))
                  for t in ("1100", "1105", "1110")])
    assert p.shown.endswith("g1108.png")                  # main on 11:10
    v._scrubbed(1)                                        # main on 11:05
    assert p.shown.endswith("g1103.png")
    v._scrubbed(0)                                        # 11:00
    assert p.shown.endswith("g1058.png")
    # Main older than anything the pane holds: its oldest.
    v.add_frames([(_iso("1050"), _png(tmp_path, "b1050.png"))])
    v._scrubbed(0)
    assert p.shown.endswith("g1058.png")
    assert "N0G" in p.tag.text() and "10:58Z" in p.tag.text()


def test_one_zoom_for_every_pane(tmp_path):
    v = G.NexradSiteViewer()
    v.resize(800, 600)
    v.set_pane_count(4)
    v.begin("t", depth=6, code="N0B")
    v.add_frames([(_iso("1100"), _png(tmp_path, "b.png"))])
    v._img.set_view(3.0, 0.3, 0.6)
    v._follow_view(v._img)
    # Panes not loaded yet take the view with their first frame.
    for i, name in ((1, "g"), (2, "c")):
        pane = v.pane(i)
        pane.begin("N0G", depth=6, sig=("x",))
        pane.add_frames([(_iso("1100"), _png(tmp_path, f"{name}.png"))])
        assert pane.img.view()[0] == 3.0
    # A zoom on a linked pane drives the main pane and the others.
    v.pane(1).img.set_view(5.0, 0.5, 0.5)
    v._follow_view(v.pane(1).img)
    assert v._img.view()[0] == 5.0 and v.pane(2).img.view()[0] == 5.0
    # A different-shaped picture (the VWP wall) keeps its own view.
    wall = v.pane(3)
    wall.begin("NVW", depth=1, sig=("y",))
    wall.add_frames([(_iso("1100"), _png(tmp_path, "w.png", 300, 100))])
    v._img.set_view(2.0, 0.5, 0.5)
    v._follow_view(v._img)
    assert wall.img.view()[0] == 1.0


def test_clicking_a_pane_picks_it(tmp_path):
    v = G.NexradSiteViewer()
    got = []
    v.on_pane_picked = got.append
    v.set_pane_count(4)
    v.pick_pane(3)
    assert got == [3] and v.active_pane() == 3
    assert v.pane(3).img._accent is not None and v._img._accent is None
    v.set_pane_count(2)                  # the picked pane went away
    assert v.active_pane() == 0
    v.set_pane_count(1)
    assert v._img._accent is None, "single view wears no rim"


class _Owner:
    """Just enough launcher for the rail's pane logic."""
    for _name in ("_pick_nexrad_product", "_nexrad_check_prod",
                  "_nexrad_pane_count", "_nexrad_pane_prods",
                  "_nexrad_active_pane", "_nexrad_save_pane_prods",
                  "_pick_nexrad_panes", "_on_nexrad_pane_picked",
                  "_nexrad_pane_hint_text", "_nexrad_thr_vals",
                  "_nexrad_thr_for", "_nexrad_panel_args",
                  "_nexrad_thr_box_sync", "_nexrad_aspect",
                  "_nexrad_pane_h", "_nexrad_apply_floors",
                  "_on_nexrad_threshold",
                  "_nexrad_panes_reload", "_nexrad_site_now",
                  "_nexrad_tilt", "_pick_nexrad_l2", "_pick_nexrad_tilt",
                  "_on_nexrad_motion", "_on_nexrad_smooth"):
        locals()[_name] = getattr(W, _name)
    _nexrad_family = staticmethod(W._nexrad_family)
    for _name in ("NEXRAD_PANE_COUNTS", "NEXRAD_PANE_DEFAULTS",
                  "NEXRAD_VIEW_KM", "_PANE_NAMES", "NEXRAD_THR_FAMILIES"):
        locals()[_name] = getattr(W, _name)
    del _name

    def __init__(self):
        self.nexrad_viewer = G.NexradSiteViewer()
        self.nexrad_viewer.isVisible = lambda: True
        self.nexrad_viewer.on_pane_picked = self._on_nexrad_pane_picked
        self.radar_site = QComboBox()
        self.radar_site.addItem(G.nexrad_site_label("KHTX"))
        self.radar_nexrad_wwa = QCheckBox()
        self.radar_nexrad_wwa.setChecked(True)
        self._radar_mode = "nexrad"
        self._radar_nexrad_prod = "N0B"
        self._radar_nexrad_count = 24
        self._radar_nexrad_thr_on = True
        self._radar_nexrad_thr_vals = {"refl": 20.0, "vel": 15.0}
        self._nexrad_prod_btns = {c: QCheckBox() for c in
                                  W._nexrad_product_codes()}
        self.saved = {}
        self.main_reloads = 0

    def _update_config(self, **kw):
        self.saved.update(kw)

    def _nexrad_panel_reload(self, force=False, warm=False):
        self.main_reloads += 1


def _lanes(monkeypatch):
    started = []
    monkeypatch.setattr(G, "_start_lane",
                        lambda proc, prog, args: started.append(list(args)))
    return started


def test_a_product_pick_goes_to_the_picked_pane(monkeypatch):
    started = _lanes(monkeypatch)
    o = _Owner()
    o._pick_nexrad_panes(4)
    assert [a[2] for a in started] == ["N0G", "N0C", "N0X"]
    assert o.saved["radar_nexrad_panes"] == 4
    started.clear()
    o.nexrad_viewer.pick_pane(2)
    assert o._nexrad_prod_btns["N0C"].isChecked()
    o._pick_nexrad_product("N0K")
    assert [a[2] for a in started] == ["N0K"], "only the picked pane reloads"
    assert o._radar_nexrad_prod == "N0B" and o.main_reloads == 0
    assert o.saved["radar_nexrad_pane_prods"] == ["N0B", "N0G", "N0K", "N0X"]
    # Back on the main pane, a pick is the rail's own product again.
    o.nexrad_viewer.pick_pane(0)
    o._pick_nexrad_product("N1B")
    assert o._radar_nexrad_prod == "N1B" and o.main_reloads == 1
    # Asked again with nothing changed: nothing restarts.
    started.clear()
    o._nexrad_panes_reload()
    assert started == []


def test_the_smooth_switch_rerenders_every_pane_smoothed(monkeypatch):
    """Smooth is a re-render, like Warnings: saved at once under its own
    key, the main pane reloaded, and each linked pane restarted with
    --smooth (its sig carries the flag, so a flip is not "already
    showing this")."""
    started = _lanes(monkeypatch)
    o = _Owner()
    assert "--smooth" not in o._nexrad_panel_args("KHTX", "N0B", 24, True)
    o._pick_nexrad_panes(2)
    assert started and "--smooth" not in started[-1]
    started.clear()
    o._on_nexrad_smooth(True)
    assert o.saved["radar_nexrad_smooth"] is True and o.main_reloads == 1
    assert "--smooth" in o._nexrad_panel_args("KHTX", "L2VEL@0.5", 24, True)
    o._nexrad_panes_reload()          # what the real main reload goes on to
    assert [a[2] for a in started] == ["N0G"]
    assert "--smooth" in started[0]
    started.clear()
    o._nexrad_panes_reload()
    assert started == [], "nothing changed: nothing restarts"
    o._on_nexrad_smooth(False)
    o._nexrad_panes_reload()
    assert o.saved["radar_nexrad_smooth"] is False
    assert len(started) == 1 and "--smooth" not in started[0]


def test_every_pane_draws_one_window_and_the_floor_is_not_a_render(
        monkeypatch):
    started = _lanes(monkeypatch)
    o = _Owner()
    b = o._nexrad_panel_args("KHTX", "N0B", 24, True)
    g = o._nexrad_panel_args("KHTX", "N0G", 24, False)
    assert b[b.index("--view-km") + 1] == "300" and "--no-wwa" in g
    assert "--threshold" not in b + g
    o._pick_nexrad_panes(4)
    v = o.nexrad_viewer
    assert v._floor == 20.0                               # N0B, dBZ
    assert [v.pane(i).floor for i in (1, 2, 3)] == [15.0, 0.8, 0.5]
    # The slider moves: floors change, nothing is spawned.
    started.clear()
    from PyQt6.QtWidgets import QCheckBox, QDoubleSpinBox
    o.radar_nexrad_thr_on = QCheckBox()
    o.radar_nexrad_thr_on.setChecked(True)
    o.radar_nexrad_thr_val = QDoubleSpinBox()
    o.radar_nexrad_thr_val.setRange(-30, 75)
    o.radar_nexrad_thr_val.setValue(23.0)
    o._on_nexrad_threshold()
    assert v._floor == 23.0 and started == [] and o.main_reloads == 0
    o.radar_nexrad_thr_on.setChecked(False)
    o._on_nexrad_threshold()
    assert v._floor is None and v.pane(1).floor is None and started == []
    assert o._nexrad_thr_for("HHC") is None and o._nexrad_thr_for("NVW") is None


def test_the_floor_is_a_pixel_swap_against_the_frames_layers(tmp_path):
    """nexrad_tools.apply_floor: index gray g is lo + (g-1)*step; gates
    under the floor take the echo-free frame's pixel, by magnitude for
    velocity; no-echo (0) and past-the-top (255) never move."""
    import json
    import numpy as np
    from PIL import Image
    import nexrad_tools as nt
    frame = str(tmp_path / "f.png")
    clear_p, idx_p = nt.layer_paths(frame)
    F = np.full((1, 6, 3), 200, np.uint8)
    C = np.full((1, 6, 3), 7, np.uint8)
    # value = -120 + (g-1) -> grays for -20, -5, 0 (no echo), 5, 20, top
    idx = np.array([[101, 116, 0, 126, 141, 255]], np.uint8)
    Image.fromarray(F).save(frame)
    Image.fromarray(C).save(clear_p)
    Image.fromarray(idx, "L").save(idx_p)
    json.dump({"lo": -120.0, "step": 1.0, "symmetric": True},
              open(tmp_path / "table.json", "w"))
    out = nt.apply_floor(frame, 10.0)
    assert out[0, :, 0].tolist() == [200, 7, 200, 7, 200, 200]
    json.dump({"lo": -120.0, "step": 1.0, "symmetric": False},
              open(tmp_path / "table.json", "w"))
    nt._TABLES.clear()
    out = nt.apply_floor(frame, 10.0)
    assert out[0, :, 0].tolist() == [7, 7, 200, 7, 200, 200]
    assert nt.apply_floor(frame, None) is None
    os.remove(idx_p)
    assert nt.apply_floor(frame, 10.0) is None, "no layers: shown as is"


def test_level_ii_loads_at_the_rail_tilt_and_the_tilt_moves_only_level_ii(
        monkeypatch):
    """The Level II band: a moment button is a product pick at the rail's
    tilt (L2VEL@1.3) into the picked pane; the tilt picker moves every
    Level II pane together, reloads only those, and never touches a Level
    III pane."""
    started = _lanes(monkeypatch)
    o = _Owner()
    o._pick_nexrad_panes(4)                     # N0B | N0G / N0C | N0X
    o._radar_nexrad_tilt = 1.3
    started.clear()
    o.nexrad_viewer.pick_pane(1)
    o._pick_nexrad_l2("VEL")
    o.nexrad_viewer.pick_pane(2)
    o._pick_nexrad_l2("RHO")
    assert [a[2] for a in started] == ["L2VEL@1.3", "L2RHO@1.3"]
    assert o.saved["radar_nexrad_pane_prods"] == [
        "N0B", "L2VEL@1.3", "L2RHO@1.3", "N0X"]
    started.clear()
    o._pick_nexrad_tilt(3.1)
    assert [a[2] for a in started] == ["L2VEL@3.1", "L2RHO@3.1"]
    assert o._radar_nexrad_prod == "N0B" and o.main_reloads == 0
    assert o.saved["radar_nexrad_tilt"] == 3.1
    started.clear()
    o._pick_nexrad_tilt(3.1)
    assert started == [], "the same tilt again reloads nothing"
    # On the main pane a Level II pick is the rail's own product, and the
    # tilt then reloads the main pane (which takes the linked ones along).
    o.nexrad_viewer.pick_pane(0)
    o._pick_nexrad_l2("REF")
    assert o._radar_nexrad_prod == "L2REF@3.1" and o.main_reloads == 1
    o._pick_nexrad_tilt(0.5)
    assert o._radar_nexrad_prod == "L2REF@0.5" and o.main_reloads == 2
    assert o.saved["radar_nexrad_prod"] == "L2REF@0.5"


def test_level_ii_moments_threshold_by_their_own_family():
    o = _Owner()
    for code, fam in (("L2REF@0.5", "refl"), ("L2VEL@1.3", "vel"),
                      ("L2SW@0.5", "sw"), ("L2ZDR@0.5", "zdr"),
                      ("L2RHO@0.5", "cc"), ("L2KDP@0.5", "kdp"),
                      ("L2PHI@0.5", "phi")):
        assert W._nexrad_family(code) == fam
        assert fam in W.NEXRAD_THR_FAMILIES
    assert o._nexrad_thr_for("L2VEL@0.5") == 15.0, "velocity's own value"
    assert o._nexrad_thr_for("L2SW@0.5") == W.NEXRAD_THR_FAMILIES["sw"][5]


def test_every_menu_product_has_a_family_or_is_classes():
    for code in W._nexrad_product_codes():
        fam = W._nexrad_family(code)
        if code in ("HHC", "NVW"):
            assert fam is None
        else:
            assert fam in W.NEXRAD_THR_FAMILIES, code


def test_velocity_is_cut_by_speed_and_hhc_is_left_alone(monkeypatch, tmp_path):
    import numpy as np
    import radar_nexrad as rn
    grabbed = []
    data = np.ma.array([[-30.0, -5.0, 0.0, 5.0, 30.0]])

    def fake_read(_p):
        return dict(kind="radial", az=np.array([0.0, 1.0]),
                    rng=np.linspace(0, 300, 6), data=data.copy(), rf=None,
                    valid=None, el=0.5, lat=None, lon=None, vcp=212,
                    op_mode=2)
    monkeypatch.setattr(rn, "read_level3", fake_read)

    class _Stop(Exception):
        pass

    def grab(ax, x, y, d, **kw):
        grabbed.append(np.ma.getmaskarray(d).tolist())
        raise _Stop
    monkeypatch.setattr(rn.GeoAxes if hasattr(rn, "GeoAxes") else
                        __import__("cartopy.mpl.geoaxes",
                                   fromlist=["GeoAxes"]).GeoAxes,
                        "pcolormesh", grab)
    for code in ("N0G", "HHC"):
        try:
            rn.render_ppi("x.nids", "KHTX", code, str(tmp_path / "f.png"),
                          wwa=False, counties=False, threshold=10.0)
        except _Stop:
            pass
    assert grabbed[0] == [[False, True, True, True, False]]
    assert grabbed[1] == [[False] * 5]


def test_a_frame_of_the_panes_shape_fills_it_and_the_vwp_is_fitted(tmp_path):
    """Frames are drawn near the pane's shape (--aspect); the sliver between
    two shape steps is cropped, not letterboxed. A picture of another shape
    altogether -- the VWP wall in a tall pane -- is still fitted whole."""
    v = G.NexradSiteViewer()
    img = v._img
    img.resize(800, 400)
    img.set_frame(QPixmap(_png(tmp_path, "w.png", 900, 400)))   # 2.25 vs 2.0
    assert abs(img._fit_scale() - 800 / 900) > 1e-6
    assert abs(img._fit_scale() - 1.0) < 1e-9                   # height filled
    img.set_frame(QPixmap(_png(tmp_path, "sq.png", 400, 400)))  # far off shape
    assert abs(img._fit_scale() - 1.0) < 1e-9                   # fitted whole
    img.resize(400, 800)
    assert abs(img._fit_scale() - 1.0) < 1e-9


def test_the_pane_asks_for_its_own_shape_and_height():
    W_ = G.NexradSiteViewer
    assert W_.aspect_step(775, 340) == 2.5          # a quad pane
    assert W_.aspect_step(1550, 680) == 2.5         # single, same shape
    assert W_.aspect_step(775, 680) == 1.0          # a dual pane
    assert W_.height_step(340) == 300 and W_.height_step(680) == 650
    v = G.NexradSiteViewer()
    got = []
    v.on_shape_changed = got.append
    v.isVisible = lambda: True
    v._img.resize(775, 340)
    v._shape_settled()
    assert got == [2.5] and v.pane_h() == 300
    v._shape_settled()                               # nothing moved: quiet
    assert got == [2.5]
    v._img.resize(1550, 690)                         # same shape, taller
    v._shape_settled()
    assert got == [2.5, 2.5] and v.pane_h() == 650


def test_lanes_are_told_the_panes_shape():
    o = _Owner()
    o.nexrad_viewer.set_aspect(2.5)
    o.nexrad_viewer.set_pane_h(300)
    a = o._nexrad_panel_args("KHTX", "N0B", 24, True)
    assert a[a.index("--aspect") + 1] == "2.5"
    assert a[a.index("--pane-h") + 1] == "300"


def test_the_pane_pops_out_and_closing_puts_it_back():
    from PyQt6.QtWidgets import QVBoxLayout, QWidget
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.addWidget(QWidget())
    v = G.NexradSiteViewer()
    lay.addWidget(v, 1)
    v.set_popped_out(True)
    assert v.popped_out() and v.isWindow()
    assert lay.indexOf(v) < 0 and lay.indexOf(v.popout_stub()) == 1
    v.popout_stub().hide()               # the page flipped to Mosaics meanwhile
    v.close()                            # the window's own close button
    assert not v.popped_out() and not v.isWindow()
    assert lay.indexOf(v) == 1 and lay.stretch(1) == 1
    assert v.isHidden(), "put back into a page that no longer shows it"
    assert v.popout_stub() is None


def test_the_rail_hint_names_the_product_actually_picked(monkeypatch):
    _lanes(monkeypatch)
    o = _Owner()
    from PyQt6.QtWidgets import QLabel
    o.radar_nexrad_pane_hint = QLabel()
    o._pick_nexrad_panes(4)
    o.nexrad_viewer.pick_pane(2)
    o.nexrad_viewer.pick_pane(0)
    o._pick_nexrad_product("N1B")
    assert "top left" in o.radar_nexrad_pane_hint.text()
    assert "(N1B)" in o.radar_nexrad_pane_hint.text()


def test_the_analysis_band_follows_the_tilt_only_where_it_has_one(
        monkeypatch):
    """Level II Analysis: DV and SRV are made from one velocity cut and step
    with the tilt picker like a moment; the column products (L2MESH) are
    the whole volume's, carry no tilt, and the picker leaves them be. SRV's
    lane carries the storm motion: Bunkers until one is typed."""
    from PyQt6.QtWidgets import QLineEdit
    started = _lanes(monkeypatch)
    o = _Owner()
    o.radar_nexrad_motion_edit = QLineEdit()
    o._pick_nexrad_panes(4)
    o._radar_nexrad_tilt = 1.3
    started.clear()
    o.nexrad_viewer.pick_pane(1)
    o._pick_nexrad_l2("SRV")
    o.nexrad_viewer.pick_pane(2)
    o._pick_nexrad_l2("MESH")
    assert [a[2] for a in started] == ["L2SRV@1.3", "L2MESH"]
    srv = started[0]
    assert srv[srv.index("--motion") + 1] == "bunkers"
    assert "--motion" not in started[1]
    started.clear()
    o._pick_nexrad_tilt(3.1)
    assert [a[2] for a in started] == ["L2SRV@3.1"]
    assert o.saved["radar_nexrad_pane_prods"] == [
        "N0B", "L2SRV@3.1", "L2MESH", "N0X"]
    # A motion typed by hand reloads the SRV pane with it; nonsense is
    # refused and changes nothing.
    started.clear()
    o.radar_nexrad_motion_edit.setText("240/35")
    o._on_nexrad_motion()
    assert o.saved["radar_nexrad_motion"] == "240/35"
    assert [a[2] for a in started] == ["L2SRV@3.1"]
    assert started[0][started[0].index("--motion") + 1] == "240/35"
    started.clear()
    o.radar_nexrad_motion_edit.setText("northeast-ish")
    o._on_nexrad_motion()
    assert started == [] and o.saved["radar_nexrad_motion"] == "240/35"
    o.radar_nexrad_motion_edit.setText("")
    o._on_nexrad_motion()
    assert o.saved["radar_nexrad_motion"] == ""
    assert started[-1][started[-1].index("--motion") + 1] == "bunkers"
    # The threshold families cover the new products.
    for code in ("L2SRV@0.5", "L2ET", "L2VILD", "L2MESH", "L2POSH"):
        assert o._nexrad_family(code) in o.NEXRAD_THR_FAMILIES, code
