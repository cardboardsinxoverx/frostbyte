import datetime as dt
import time
import numpy as np
from PyQt6.QtCore import QObject
from PyQt6.QtGui import QImage, QColor
from PyQt6.QtWidgets import QApplication

import sector_map

# Ensure QApplication exists for QTimer / QObject tests. Named, not QApplication([]):
# an empty argv leaves QtWebEngine without a program name and aborts the first
# QWebEngineView any later test builds -- see test_job_cancel.py.
app = QApplication.instance() or QApplication(["frostbyte-tests"])


def test_bird_preview_is_slow():
    assert not sector_map.bird_preview_is_slow("GOES-East (GOES-19)")
    assert not sector_map.bird_preview_is_slow("GOES-West (GOES-18)")
    assert sector_map.bird_preview_is_slow("Meteosat-0° (0.0°E)")
    assert sector_map.bird_preview_is_slow("Meteosat-9 (IODC, 45.5°E)")
    assert sector_map.bird_preview_is_slow("GOES-East + Meteosat-0° (Composite)")


def test_preview_product_label():
    label_goes = sector_map.preview_product_label("goes-19", "13")
    assert "Clean IR" in label_goes or "10.3" in label_goes

    label_meteosat = sector_map.preview_product_label("meteosat-0deg", "geocolor")
    assert label_meteosat is not None


def test_frame_age_note():
    now_utc = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    recent_str = (now_utc - dt.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M UTC")
    assert sector_map._frame_age_note(recent_str) == ""

    # Test old timestamp (> 3 hours ago)
    old_str = (now_utc - dt.timedelta(hours=5)).strftime("%Y-%m-%d %H:%M UTC")
    assert "old" in sector_map._frame_age_note(old_str)


def test_mostly_dark():
    # Completely dark RGBA image
    dark_arr = np.zeros((100, 100, 4), dtype=np.uint8)
    dark_arr[..., 3] = 255  # Fully opaque black
    assert sector_map._mostly_dark(dark_arr)

    # Bright RGBA image
    bright_arr = np.full((100, 100, 4), 200, dtype=np.uint8)
    bright_arr[..., 3] = 255
    assert not sector_map._mostly_dark(bright_arr)


class DummyImageryPanel(QObject, sector_map._MapImageryMixin):
    def __init__(self):
        super().__init__()
        self._imagery_init()

    def _set_caption(self, base=None, note=None):
        if base is not None:
            self._cap_base = base
        if note is not None:
            self._cap_note = note


def test_imagery_cache():
    panel = DummyImageryPanel()

    # Create dummy QImage
    qimg = QImage(100, 100, QImage.Format.Format_ARGB32)
    qimg.fill(QColor(255, 0, 0))

    key = ("goes-19", (-100, -50, 20, 50), "13")
    panel._cache_frame(key, qimg, "GOES-East · IR 13")

    cached = panel._cached_frame(key)
    assert cached is not None
    img, cap = cached
    assert cap == "GOES-East · IR 13"
    assert img.width() == 100

    # Non-existent key
    assert panel._cached_frame("invalid_key") is None


def test_imagery_debounce():
    panel = DummyImageryPanel()

    def dummy_worker(token):
        return ([], "done")

    # Call _fetch_soon with 100ms debounce
    panel._fetch_soon(dummy_worker, loading="Loading...", debounce_ms=100)
    assert panel._img_pending is not None

    # Cancel before debounce timer fires
    panel._cancel_pending()
    assert panel._img_pending is None


def test_map_player_controls():
    controls = sector_map.MapPlayerControls()
    assert not controls._playing
    assert controls.scrubber.maximum() == 0

    controls.update_state(2, 8, "2026-08-06 02:30 UTC")
    assert controls.scrubber.maximum() == 7
    assert controls.scrubber.value() == 2
    assert "Frame 3 / 8" in controls.frame_label.text()
    assert "2026-08-06 02:30 UTC" in controls.frame_label.text()

    # Toggle play state
    controls.btn_play.click()
    assert controls._playing
    assert controls.btn_play.text() == "❚❚"

    controls.btn_play.click()
    assert not controls._playing
    assert controls.btn_play.text() == "▶"

    # Cycle speed
    initial_speed = controls.btn_speed.text()
    controls.btn_speed.click()
    assert controls.btn_speed.text() != initial_speed

    # Toggle rocker mode
    assert not controls.rocker_mode
    controls.btn_mode.click()
    assert controls.rocker_mode
    assert controls.btn_mode.text() == "🔀"

    # Frame count selector choices (6, 12, 24, 48, 96)
    counts = [controls.combo_frames.itemData(i) for i in range(controls.combo_frames.count())]
    assert counts == [6, 12, 24, 48, 96]

    # Stride interval selector choices (all, 2n, 4n, 6n, 12n)
    strides = [controls.combo_stride.itemData(i) for i in range(controls.combo_stride.count())]
    assert strides == [1, 2, 4, 6, 12]


# A bird carrying enough CONUS-area sectors to earn a region page, one
# continental view too big for any region to claim (so it stays on the index),
# and one sector with no box at all. Real sector keys — the boxes come from
# sat.py — but a made-up bird, so the test doesn't move every time the menus do.
_NAV_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
    "SPC: Midwest": "composite_mw",
    "SPC: Northeast": "composite_ne",
    "North America (w/ Central America)": "composite_na",
    "Full Disk": "goes_east_fd",
}}}

# Module-level, so the panel outlives the test. Building one starts a daemon
# thread rendering its basemap; let the panel be collected while that thread is
# still going and the emit lands on a freed _BasemapSignals, which surfaces as a
# RuntimeError traceback from a thread nobody is watching.
_nav_panels = []


def test_sector_pick_walks_the_map_to_the_level_that_draws_it():
    """Picking a sector in the card's combo has to land the map where that
    sector's box IS. Both directions: into a region page for a sector the
    region claims, and back OUT to the index for a continental view that no
    region claims. The way out was missing — pick CONUS, then North America,
    and the map stayed on the CONUS page with nothing lit, because the NA box
    is not drawn there."""
    panel = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(panel)
    assert list(panel._regions) == ["CONUS"]
    assert "composite_na" in panel._loose        # too big for CONUS to claim
    assert panel._region is None                 # opens on the index

    panel.show_sector("composite_se", "SPC: Southeast")
    assert panel._region == "CONUS"              # in, to the page that has it

    panel.show_sector("composite_na", "North America (w/ Central America)")
    assert panel._region is None                 # and back out again

    panel.show_sector("composite_conus", "CONUS")
    assert panel._region == "CONUS"

    # No box on any page (full disks, floaters): stay where the user was and
    # let the caption say so, rather than throwing away their region view.
    panel.show_sector("goes_east_fd", "Full Disk")
    assert panel._region == "CONUS"
    assert "no fixed box" in panel._sel_note("goes_east_fd", "Full Disk")


def test_a_box_that_runs_past_the_limb_still_gets_the_part_it_can_see():
    """Partly off the disk is not off the disk. _geos_frac_box returning None
    is the caller's "no imagery" signal, and the continental views all run past
    one bird's limb — North America from GOES-East is over the horizon in the
    northwest — so an all-or-nothing test reported "Live imagery unavailable"
    for a view that is two thirds visible. Offline: the geometry decides this,
    no tiles are fetched."""
    conus = [-130.5, -62.5, 21.5, 58.5]
    na = [-170.0, -52.0, 7.0, 75.0]
    na_padded = [-182.5, -49.0, -2.5, 77.5]        # the index view's framing

    for box in (conus, na, na_padded):
        frac = sector_map._geos_frac_box("goes-19", box)
        assert frac is not None, box
        fx0, fx1, fy0, fy1 = frac
        assert 0.0 <= fx0 < fx1 <= 1.0, box
        assert 0.0 <= fy0 < fy1 <= 1.0, box

    # The one past the limb asks for a WIDER slice of the disk than CONUS does,
    # so it isn't quietly collapsing to some tiny visible corner.
    c, n = (sector_map._geos_frac_box("goes-19", b) for b in (conus, na))
    assert (n[1] - n[0]) > (c[1] - c[0])

    # A box on the far side of the planet is still None — that one really is
    # off this bird's disk, and the caller wants to hear so.
    assert sector_map._geos_frac_box("goes-19", [100.0, 160.0, 5.0, 35.0]) is None


def test_geography_lines_stay_out_of_the_boxes_voice():
    """Two rules the over-imagery geography has to keep. Every line is cyan
    WRAPPED IN BLACK, so it survives a white cloud top and a night ocean in the
    same frame; and the ocean/land boundary is its own color, separate from the
    political lines. Neither may take cyan_hi — that is the sector boxes' hover
    and selected color, and geography is backdrop."""
    pal = sector_map.PAL
    assert pal["m_line_wrap"] == "#000000"
    assert pal["m_coast_hi"] != pal["m_border_hi"]      # ocean/land vs political
    for token in ("m_coast_hi", "m_border_hi", "m_state_hi"):
        assert pal[token] != pal["cyan_hi"], token


