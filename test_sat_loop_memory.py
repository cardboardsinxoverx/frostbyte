"""What a satellite map loop costs while it builds: pictures and drapes.

A loop is up to 96 frames of up to 9 MB each, and every frame of it is turned
into a QImage for the panel while the rest are still downloading. These pin
that each frame is paid for once: built once however many loop workers land
together, and drawn to the panel no more often than _PARTIAL_EMIT_S allows.
"""
import threading
import time
import types

import numpy as np
from PyQt6.QtWidgets import QApplication

import sector_map

app = QApplication.instance() or QApplication(["frostbyte-tests"])


class _SatMapStandIn:
    """Just enough of SatSectorMapDialog for its own _refresh_imagery to build
    the fetch worker, which the test then runs where it likes."""
    _STALE_S = sector_map._MapImageryMixin._STALE_S
    _PARTIAL_EMIT_S = sector_map._MapImageryMixin._PARTIAL_EMIT_S
    _RADAR_OVERLAY_FRAMES = sector_map.SatSectorMapDialog._RADAR_OVERLAY_FRAMES
    _overlay_glm = False
    _overlay_radar = False
    _alive = True

    def __init__(self, sat_id, extent, w, h, frames, product=None):
        self.bird_combo = types.SimpleNamespace(currentText=lambda: "Test Bird")
        self._geo_panel = types.SimpleNamespace(extent=list(extent), width=w,
                                                height=h)
        self._sat_id = sat_id
        self._num_frames = frames
        self._product_code = product
        self._img_token = 0
        self.emitted = []                       # (token, frames, monotonic)
        self.worker = None

    def _imagery_ids_for_bird(self, bird):
        return [self._sat_id]

    def _cached_frame(self, key):
        return None

    def _cache_frame(self, *a, **k):
        pass

    def _emit_imagery(self, pairs, caption, token):
        self.emitted.append((token, pairs, time.monotonic()))

    def _emit_note(self, text, token):
        pass

    def _fetch_soon(self, worker, loading, debounce_ms=0):
        self.worker = worker

    def build(self):
        sector_map.SatSectorMapDialog._refresh_imagery(self, force=True)
        self._img_token += 1
        return self._img_token, self.worker


_STAMPS = [f"2026-09-16 12:{m:02d} UTC" for m in (0, 10, 20, 30)]


def test_frames_landing_together_are_each_built_once_and_drawn_once(
        monkeypatch):
    """Four loop workers finish their first slots in the same instant -- the
    common case at the start of every loop -- and all call the progress hook
    at once. Each slot's picture is built once, and those four arrivals make
    one drape, not four."""
    w, h, workers = 64, 48, 4
    m = _SatMapStandIn("goes-19", [-100.0, -80.0, 25.0, 40.0], w, h, frames=8)
    monkeypatch.setattr(sector_map, "fetch_map_imagery_multi",
                        lambda *a, **k: None)
    built = []
    real_qimage = sector_map._qimage_from_array

    def _slow_qimage(arr):
        built.append(int(arr[0, 0, 0]))
        time.sleep(0.03)                    # a 9 MB copy, give or take
        return real_qimage(arr)

    monkeypatch.setattr(sector_map, "_qimage_from_array", _slow_qimage)
    during = {}

    def _loop(ids, extent, ow, oh, product=None, num_frames=6,
              cache_only=False, progress=None, reuse=(), keep_going=None,
              **_k):
        if cache_only:
            return []
        frames = []
        for i, ts in enumerate(_STAMPS):
            a = np.full((h, w, 4), 40 + i, np.uint8)
            frames.append((a, ts, "GeoColor", None))
        landed, lock = [], threading.Lock()
        together = threading.Barrier(workers)

        def _worker(i):
            with lock:
                landed.append(frames[i])
            together.wait(5)
            with lock:
                snap = sorted(landed, key=lambda f: f[1])
                n = len(landed)
            progress(n, num_frames, snap)

        threads = [threading.Thread(target=_worker, args=(i,))
                   for i in range(workers)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        during["built"] = list(built)
        during["drapes"] = [e for e in m.emitted if len(e[1]) > 1]
        return frames

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop_multi", _loop)
    token, work = m.build()
    out = work(token)

    assert len(out) == 4
    assert sorted(during["built"]) == [40, 41, 42, 43], during["built"]
    assert len(during["drapes"]) <= 1, len(during["drapes"])
