"""The radar map's RainViewer loop stops when the reader has moved on.

The Radar page's map fetches a RainViewer loop wherever NOAA MRMS does not
reach, and radar_world sizes each loop to fill RainViewer's whole per-minute
budget by itself, behind one process-wide pacer. A loop superseded by a quick
region pick used to keep stitching every frame, spending the next minute's
requests while the loop the reader clicked through to sat on "Loading current
echoes…" behind it. The satellite map and the MRMS loop already stop on
`keep_going`; these pin the same contract on the RainViewer path, from the
panel's worker down to a tile parked on the pacer.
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
import collections
import threading
import time
import types

import numpy as np

import radar_world
import sector_map


def _full_window(monkeypatch):
    """The pacer's trailing minute, already spent."""
    now = time.monotonic()
    calls = collections.deque([now] * radar_world.RV_RATE_BUDGET)
    monkeypatch.setattr(radar_world, "_rv_calls", calls)
    return calls


def test_a_request_parked_on_the_pacer_lets_go_without_taking_a_slot(
        monkeypatch):
    calls = _full_window(monkeypatch)
    wanted = [True]
    threading.Timer(0.3, lambda: wanted.__setitem__(0, False)).start()
    t0 = time.monotonic()
    try:
        radar_world._rv_pace(keep_going=lambda: wanted[0])
    except radar_world.Cancelled:
        pass
    else:
        raise AssertionError("the pacer handed a slot to an abandoned fetch")
    # Half a second of re-asking, not the minute the window has left.
    assert time.monotonic() - t0 < 2.0
    assert len(calls) == radar_world.RV_RATE_BUDGET


def test_a_mosaic_abandoned_on_the_pacer_never_reaches_the_network(
        monkeypatch):
    _full_window(monkeypatch)
    gets = []
    monkeypatch.setattr(radar_world, "_session", lambda: types.SimpleNamespace(
        get=lambda url, timeout=None: gets.append(url)))
    wanted, raised = [True], []

    def _stitch():
        try:
            radar_world._stitch_tiles("https://fb-test.invalid",
                                      f"/v2/radar/{time.time_ns()}",
                                      [5.0, 25.0, 40.0, 55.0], 4,
                                      keep_going=lambda: wanted[0])
        except radar_world.Cancelled:
            raised.append(True)

    th = threading.Thread(target=_stitch, daemon=True)
    th.start()
    time.sleep(0.3)
    assert th.is_alive(), "nothing was waiting on the pacer"
    wanted[0] = False
    th.join(5)
    assert not th.is_alive(), "the stitch kept waiting for a slot"
    assert raised == [True]
    assert gets == []


class _RadarStandIn:
    """Just enough of RadarMapDialog for its own _refresh_imagery to build
    the fetch worker, which the test then runs where it likes."""
    _STALE_S = sector_map._MapImageryMixin._STALE_S
    _rv_zoom_for = staticmethod(sector_map.RadarMapDialog._rv_zoom_for)
    _fetch_rv_mosaic_loop = staticmethod(
        sector_map.RadarMapDialog._fetch_rv_mosaic_loop)

    def __init__(self, extent, w, h, frames):
        self._main = types.SimpleNamespace(extent=list(extent), width=w,
                                           height=h)
        self._region, self._zoom, self._scope = "Europe", None, "world"
        self._num_frames = frames
        self._alive = True
        self._img_token = 0
        self._anim_frames = []
        self.insets = []
        self.worker = None

    def _mrms_loop(self, *a, **k):
        return []                               # outside the MRMS mosaics

    def _fill_insets(self, token):
        self.insets.append(token)

    def _fetch_soon(self, worker, loading, debounce_ms=0):
        self.worker = worker


def test_a_superseded_rainviewer_loop_stops_stitching(monkeypatch):
    """A region pick while a 12-frame RainViewer loop is still stitching ends
    that loop's tile work there and then, and the dead build hands back
    nothing -- not a loop, not an inset, not an error caption."""
    frames = 12
    m = _RadarStandIn([-10.0, 30.0, 35.0, 60.0], 600, 400, frames)
    t0 = 1789560000
    manifest = {"host": "https://fb-test.invalid", "radar": {"past": [
        {"time": t0 - 600 * i, "path": f"/v2/radar/{t0 - 600 * i}"}
        for i in reversed(range(frames))]}}
    monkeypatch.setattr(radar_world, "fetch_manifest", lambda: manifest)
    monkeypatch.setattr(radar_world, "loop_budget",
                        lambda extent, zoom, n: (zoom, n))
    tiles, lock = [], threading.Lock()
    swap_at = 6

    def _tile(host, path, z, x, y, keep_going=None):
        with lock:
            tiles.append(path)
            if len(tiles) == swap_at:
                m._img_token += 1               # the reader picked a region
        time.sleep(0.01)
        return np.zeros((radar_world.TILE_SIZE, radar_world.TILE_SIZE, 4),
                        np.uint8)

    monkeypatch.setattr(radar_world, "_fetch_tile", _tile)
    sector_map.RadarMapDialog._refresh_imagery(m, force=True)
    m._img_token += 1
    token = m._img_token

    zoom = min(5, sector_map.RadarMapDialog._rv_zoom_for(m._main.extent, 600))
    per_frame = radar_world.tile_count(m._main.extent, zoom)
    assert frames * per_frame > swap_at + 6     # a whole loop is far more

    got = m.worker(token)
    assert got is None, "a superseded loop still handed something back"
    # What was already started when the pick landed may finish -- one
    # stitch's workers -- and nothing after it.
    assert len(tiles) <= swap_at + 6, len(tiles)
    assert m.insets == []
