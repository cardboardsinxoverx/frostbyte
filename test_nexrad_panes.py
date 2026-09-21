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
4. Every pane draws the same window (--view-km), and the threshold rides
   every pane's argv in that product's own unit -- a floor per family --
   except HHC and the VWP, which have no scale to cut.
"""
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
                  "_nexrad_thr_box_sync",
                  "_nexrad_panes_reload", "_nexrad_site_now"):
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


def test_every_pane_draws_one_window_and_its_own_floor():
    o = _Owner()
    b = o._nexrad_panel_args("KHTX", "N0B", 24, True)
    g = o._nexrad_panel_args("KHTX", "N0G", 24, False)
    c = o._nexrad_panel_args("KHTX", "N0C", 24, True)
    h = o._nexrad_panel_args("KHTX", "HHC", 24, True)
    assert b[b.index("--view-km") + 1] == "300"
    assert g[g.index("--view-km") + 1] == "300"
    assert b[b.index("--threshold") + 1] == "20"
    assert g[g.index("--threshold") + 1] == "15" and "--no-wwa" in g
    assert c[c.index("--threshold") + 1] == "0.8"        # CC's default
    assert "--threshold" not in h, "hydrometeor classes have no scale"
    assert "--threshold" not in o._nexrad_panel_args("KHTX", "NVW", 24, True)
    o._radar_nexrad_thr_on = False
    assert "--threshold" not in o._nexrad_panel_args("KHTX", "N0B", 24, True)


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
