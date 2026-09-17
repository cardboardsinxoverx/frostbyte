"""The NEXRAD pane's five-minute catch-up, on a stand-in launcher.

The real WeatherLauncherApp._nexrad_panel_reload / _nexrad_panel_refresh run
on an owner that holds a real NexradSiteViewer and records what it would
have spawned, so no launcher is built and no render process starts.

WHAT THIS PINS.

1. The VWP is one wall, not a loop. Each catch-up's wall is filed under the
   newest volume's name, and a pane kept to the rail's depth held every one
   of them: an hour on the page was a twelve-frame "loop" of stale walls.
"""
import os

from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui as G                                       # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
W = G.WeatherLauncherApp


class _Owner:
    _nexrad_panel_reload = W._nexrad_panel_reload
    _nexrad_panel_refresh = W._nexrad_panel_refresh
    _nexrad_product_label = W._nexrad_product_label
    NEXRAD_PRODUCT_MENU = W.NEXRAD_PRODUCT_MENU

    def __init__(self, code="N0B", n=24, icao="KVWX"):
        self.nexrad_viewer = G.NexradSiteViewer()
        self.nexrad_viewer.isVisible = lambda: True       # on screen
        self.radar_site = QComboBox()
        self.radar_site.addItem(G.nexrad_site_label(icao))
        self.radar_nexrad_wwa = QCheckBox()
        self._radar_mode = "nexrad"
        self._radar_nexrad_prod = code
        self._radar_nexrad_count = n
        self._nexrad_panel_sig = None
        self._nexrad_proc = None
        self.spawned = []

    def _nexrad_stop_proc(self):
        self._nexrad_proc = None

    def _nexrad_fps_value(self):
        return 8

    def _nexrad_spawn(self, icao, code, n, wwa):
        self.spawned.append((icao, code, n, wwa))
        self._nexrad_proc = object()

    def land(self, valid_iso, path):
        """The render speaks its frame and exits."""
        self.nexrad_viewer.add_frame(valid_iso, path)
        self.nexrad_viewer.finish()
        self._nexrad_proc = None


def test_vwp_catch_ups_keep_one_wall_not_a_pile_of_them():
    o = _Owner(code="NVW", n=24)
    v = o.nexrad_viewer
    o._nexrad_panel_reload()
    assert len(o.spawned) == 1
    o.land("2026-09-17T12:00:00+00:00", "/nowhere/kvwx_nvw_20260917_1200_x24.png")
    for k, stamp in enumerate(("1205", "1210", "1215"), start=1):
        o._nexrad_panel_refresh()
        assert len(o.spawned) == 1 + k
        o.land(f"2026-09-17T{stamp[:2]}:{stamp[2:]}:00+00:00",
               f"/nowhere/kvwx_nvw_20260917_{stamp}_x24.png")
    assert v.frame_count() == 1, f"{v.frame_count()} walls held after 3 catch-ups"
    assert v.frame_paths() == ["/nowhere/kvwx_nvw_20260917_1215_x24.png"]


def test_a_scan_loop_still_keeps_the_count_the_rail_asked_for():
    o = _Owner(code="N0B", n=3)
    v = o.nexrad_viewer
    o._nexrad_panel_reload()
    for i in range(3):
        v.add_frame(f"2026-09-17T12:0{i}:00+00:00", f"/nowhere/{i}.png")
    o.land("2026-09-17T12:02:00+00:00", "/nowhere/2.png")
    o._nexrad_panel_refresh()
    o.land("2026-09-17T12:03:00+00:00", "/nowhere/3.png")
    assert v.frame_paths() == ["/nowhere/1.png", "/nowhere/2.png", "/nowhere/3.png"]
