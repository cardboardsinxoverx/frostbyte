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


