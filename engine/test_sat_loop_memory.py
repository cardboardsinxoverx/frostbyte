"""What a satellite map loop costs while it builds: pictures and drapes.

A loop is up to 96 frames of up to 9 MB each, and every frame of it is turned
into a QImage for the panel while the rest are still downloading. These pin
that each frame is paid for once: built once however many loop workers land
together, and drawn to the panel no more often than _PARTIAL_EMIT_S allows.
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
import threading
import time
import types
from collections import OrderedDict

import numpy as np
from PyQt6.QtWidgets import QApplication

import sector_map

app = QApplication.instance() or QApplication(["frostbyte-tests"])


class _SatMapStandIn:
    """Just enough of SatSectorMapDialog for its own _refresh_imagery to build
    the fetch worker, which the test then runs where it likes."""
    _STALE_S = sector_map._MapImageryMixin._STALE_S
    _PARTIAL_EMIT_S = sector_map._MapImageryMixin._PARTIAL_EMIT_S
    # The real ones: the loop bank is part of what _refresh_imagery
    # builds now, and a stand-in that stubbed it out would be testing
    # a worker the app does not run.
    _bank_loop = sector_map._MapImageryMixin._bank_loop
    _banked_loop = sector_map._MapImageryMixin._banked_loop
    _RADAR_OVERLAY_FRAMES = sector_map.SatSectorMapDialog._RADAR_OVERLAY_FRAMES
    _overlay_glm = False
    _overlay_radar = False
    _alive = True

    def __init__(self, sat_id, extent, w, h, frames, product=None):
        self.bird_combo = types.SimpleNamespace(currentText=lambda: "Test Bird")
        self._geo_panel = types.SimpleNamespace(extent=list(extent), width=w,
                                                height=h)
        self._sat_id = sat_id               # one bird, or a composite's list
        self._num_frames = frames
        self._product_code = product
        self._img_token = 0
        self.emitted = []                       # (token, frames, monotonic)
        self.worker = None

    def _imagery_ids_for_bird(self, bird):
        if isinstance(self._sat_id, (list, tuple)):
            return list(self._sat_id)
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


# --- a refresh costs one scan, not the whole loop ----------------------------


def test_a_refresh_keeps_the_frames_already_on_screen(monkeypatch):
    """The five-minute tick exists to pick up ONE new scan, and one scan is
    what it costs.

    It used to cost the whole loop: the cache pass read all 48 slots back off
    disk, decoded them, warped them onto the panel's grid and built 48 fresh
    QImages -- to hand 47 of them back looking exactly as they already did on
    screen. The finished frames are banked instead (see _bank_loop), so the
    next build puts them straight up, hands them to the fetch as `reuse`, and
    never opens the disk cache at all.
    """
    w, h = 64, 48
    m = _SatMapStandIn("goes-19", [-100.0, -80.0, 25.0, 40.0], w, h, frames=4)
    monkeypatch.setattr(sector_map, "fetch_map_imagery_multi",
                        lambda *a, **k: None)
    slots = list(_STAMPS)
    cache_passes, fetched = [], []

    def _loop(ids, extent, ow, oh, product=None, num_frames=6,
              cache_only=False, progress=None, reuse=(), hold=None, **_k):
        """fetch_map_imagery_loop_multi's bargain: a slot one of the caller's
        held frames answers is handed back as it stands."""
        if cache_only:
            cache_passes.append(1)
            return []
        held = {f[1]: f for f in reuse or ()}
        out = []
        for ts in slots[-num_frames:]:
            if ts in held:
                out.append(held[ts])
                continue
            fetched.append(ts)
            fr = (np.full((h, w, 4), 40 + slots.index(ts), np.uint8), ts,
                  "GeoColor", None)
            out.append(hold(fr) if hold is not None else fr)
        return out

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop_multi", _loop)
    token, work = m.build()
    assert len(work(token)) == 4
    assert fetched == slots, "the first build pays for every frame"

    # Five minutes on: a new scan, and the oldest slot walks off the end.
    slots = _STAMPS[1:] + ["2026-09-16 12:40 UTC"]
    del fetched[:], cache_passes[:], m.emitted[:]
    token, work = m.build()
    out = work(token)

    assert len(out) == 4
    assert fetched == ["2026-09-16 12:40 UTC"], fetched
    assert not cache_passes, "the disk cache was read for frames already held"
    # ...and the loop went back up whole, before the fetch, rather than the
    # animation collapsing to a still and counting back up from 1.
    drapes = [e for e in m.emitted if len(e[1]) > 1]
    assert drapes and len(drapes[0][1]) == 4, \
        [len(e[1]) for e in m.emitted]
    # The three frames that stayed are the SAME PICTURES -- the very QImage
    # objects, not copies of them. Nothing was drawn again, which is the
    # whole of what this saves.
    assert ([f[0][0][1] for f in out[:3]]
            == [f[0][0][1] for f in drapes[0][1][1:]])


def test_a_refresh_only_reads_lightning_for_the_scan_it_fetched(monkeypatch):
    """Lightning covers the whole loop now — the flashes used to be one 300 s
    pull ending at the newest frame, which is why an animation wore them on
    its last picture and nowhere else. Covering four hours is hundreds of GLM
    granules, so the five-minute tick must not pay for it twice: a banked
    frame already has its own flashes drawn on, and only the new scan is
    fetched for.
    """
    w, h = 64, 48
    m = _SatMapStandIn("goes-19", [-100.0, -80.0, 25.0, 40.0], w, h, frames=4)
    m._overlay_glm = True
    monkeypatch.setattr(sector_map, "fetch_map_imagery_multi",
                        lambda *a, **k: None)
    slots = list(_STAMPS)
    asked = []

    def _glm(bird, times, extent=None, window_s=None, budget=None,
             keep_going=None):
        asked.append(list(times))
        return None, sector_map.GLM_PANEL_WINDOW_S

    monkeypatch.setattr(sector_map, "fetch_glm_flashes_loop", _glm)

    def _loop(ids, extent, ow, oh, product=None, num_frames=6,
              cache_only=False, progress=None, reuse=(), hold=None, **_k):
        if cache_only:
            return []
        held = {f[1]: f for f in reuse or ()}
        out = []
        for ts in slots[-num_frames:]:
            if ts in held:
                out.append(held[ts])
                continue
            out.append((np.full((h, w, 4), 40 + slots.index(ts), np.uint8),
                        ts, "GeoColor", None))
        return out

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop_multi", _loop)
    token, work = m.build()
    assert len(work(token)) == 4
    assert len(asked[0]) == 4, "the first build reads the whole loop"

    slots = _STAMPS[1:] + ["2026-09-16 12:40 UTC"]
    del asked[:]
    token, work = m.build()
    assert len(work(token)) == 4
    assert len(asked) == 1 and len(asked[0]) == 1, asked
    assert asked[0][0] == sector_map._ts_to_dt("2026-09-16 12:40 UTC")


def test_a_composite_may_reuse_its_own_finished_frames(monkeypatch):
    """A cache-pass seed is not reusable on a composite: it may have been
    blended out of the disk cache alone, with its fill bird's mate missing.
    A BANKED frame has no such doubt -- it was blended by a live pass and is
    the frame this call would draw -- so `reuse_blended` lets it through, and
    an East+West loop refreshes for one scan like any other.
    """
    seen = {}

    def _loop(sat_id, extent, ow, oh, product=None, reuse=(), **_k):
        seen[sat_id] = list(reuse)
        return [(np.zeros((4, 4, 4), np.uint8), "2026-09-16 12:00 UTC",
                 "GeoColor", None)]

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop", _loop)
    held = [(None, "2026-09-16 12:00 UTC", "GeoColor", None)]
    ids, ext = ["goes-19", "goes-18"], [-100.0, -80.0, 25.0, 40.0]

    sector_map.fetch_map_imagery_loop_multi(ids, ext, 64, 48, reuse=held)
    assert seen["goes-19"] == [], "a cache seed was offered to a composite"

    sector_map.fetch_map_imagery_loop_multi(ids, ext, 64, 48, reuse=held,
                                            reuse_blended=True)
    assert seen["goes-19"] == held

def test_a_reframed_map_drops_the_bank_instead_of_adapting_it(monkeypatch):
    """A frame drawn for another extent is not a saving, it is the wrong
    picture -- and holding it while its replacement is built doubles what the
    panel costs at its peak. So the bank is dropped the moment a build asks
    it for a key it does not have."""
    w, h = 64, 48
    m = _SatMapStandIn("goes-19", [-100.0, -80.0, 25.0, 40.0], w, h, frames=4)
    monkeypatch.setattr(sector_map, "fetch_map_imagery_multi",
                        lambda *a, **k: None)

    def _loop(ids, extent, ow, oh, product=None, num_frames=6,
              cache_only=False, progress=None, reuse=(), hold=None, **_k):
        if cache_only:
            return []
        assert not reuse, "a frame from the old extent was offered for reuse"
        out = []
        for i, ts in enumerate(_STAMPS):
            fr = (np.full((h, w, 4), 40 + i, np.uint8), ts, "GeoColor", None)
            out.append(hold(fr) if hold is not None else fr)
        return out

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop_multi", _loop)
    token, work = m.build()
    assert len(work(token)) == 4
    assert m._loop_bank is not None

    m._geo_panel.extent = [-90.0, -70.0, 25.0, 40.0]
    token, work = m.build()
    assert len(work(token)) == 4

# --- the warp's geometry is projected once per view --------------------------


class _Projections:
    """Counts the map-grid points pyproj is asked to project (the 41x41 box
    probe _geos_frac_box makes per call is not the warp, and is left out)."""

    def __init__(self, monkeypatch):
        import pyproj
        real = pyproj.Proj
        self.points = []
        counter = self

        class _Proj:
            def __init__(self, *a, **k):
                self._p = real(*a, **k)

            def __call__(self, x, y, *a, **k):
                if np.size(x) > 41 * 41:
                    counter.points.append(int(np.size(x)))
                return self._p(x, y, *a, **k)

        monkeypatch.setattr(pyproj, "Proj", _Proj)
        monkeypatch.setattr(sector_map, "_warp_index_cache", OrderedDict(),
                            raising=False)


def _fake_blocks(monkeypatch, seed=3):
    """Tile blocks without tiles: a random canvas per (sector, raw) at zoom 2,
    covering the tiles the real block would, stamped with the slot asked."""
    rng = np.random.default_rng(seed)
    canvases = {}

    def _block(sat_id, frac, target_px=440, max_tiles=16, product="geocolor",
               ts_override=None, sector="full_disk", raw=False,
               cache_only=False, keep_going=None):
        T, zoom = (625 if sector == "conus" else 678), 2
        n = 2 ** zoom
        tx0, tx1 = (min(n - 1, max(0, int(frac[i] * n))) for i in (0, 1))
        ty0, ty1 = (min(n - 1, max(0, int(frac[i] * n))) for i in (2, 3))
        shape = ((ty1 - ty0 + 1) * T, (tx1 - tx0 + 1) * T) + (
            () if raw else (3,))
        if (sector, raw, shape) not in canvases:
            canvases[(sector, raw, shape)] = rng.integers(
                0, 256, size=shape, dtype=np.uint8)
        return (canvases[(sector, raw, shape)], T, zoom, tx0, ty0,
                f"slot {ts_override}")

    monkeypatch.setattr(sector_map, "_slider_block", _block)
    return _block


def _reference_warp(sat_id, sector, extent, w, h, block, raw=False):
    """The warp done the plain way, whole grid at once, for comparison."""
    from pyproj import Proj
    view = sector_map._slider_view(sat_id, sector)
    frac = sector_map._geos_frac_box(sat_id, extent, sector=sector)
    canvas, T, zoom, tx0, ty0, _ts = block(sat_id, frac, sector=sector,
                                           raw=raw)
    lons, lats = np.meshgrid(np.linspace(extent[0], extent[1], w),
                             np.linspace(extent[3], extent[2], h))
    p = Proj(proj="geos", h=sector_map._SLIDER_H, lon_0=view["lon"],
             sweep=view["sweep"], ellps="WGS84")
    gx, gy = (np.asarray(v) for v in p(lons, lats))
    X = sector_map._SLIDER_H * sector_map._SLIDER_GEO[sat_id]["half"]
    Wpx = (2 ** zoom) * T
    px = (gx - view["left"]) / view["side"] * Wpx - tx0 * T
    py = (view["top"] - gy) / view["side"] * Wpx - ty0 * T
    ok = (np.isfinite(px) & np.isfinite(py)
          & (np.abs(gx) < 1e12) & (np.abs(gy) < 1e12)
          & ((gx * gx + gy * gy) <= (sector_map._LIMB_TRIM * X) ** 2))
    if view["clip"] is not None:
        cx0, cx1, cyb, cyt = view["clip"]
        ok &= (gx >= cx0) & (gx <= cx1) & (gy >= cyb) & (gy <= cyt)
    pxi = np.where(ok, px, 0).astype(np.int64)
    pyi = np.where(ok, py, 0).astype(np.int64)
    ok &= ((pxi >= 0) & (pxi < canvas.shape[1])
           & (pyi >= 0) & (pyi < canvas.shape[0]))
    if raw:
        out = np.zeros((h, w), np.uint8)
        out[ok] = canvas[pyi[ok], pxi[ok]]
        return out, ok
    out = np.zeros((h, w, 4), np.uint8)
    out[ok, :3] = canvas[pyi[ok], pxi[ok], :3]
    out[ok, 3] = 255
    return out


def test_a_loop_projects_its_map_grid_once_not_once_a_frame(monkeypatch):
    """Where each map pixel lands in a tile block depends on the bird, the
    view and the block -- not on the slot. Six frames of one view, and both
    halves of each Sandwich-style count plane, project the grid once."""
    proj = _Projections(monkeypatch)
    _fake_blocks(monkeypatch)
    ext, w, h = [-110.0, -70.0, 20.0, 50.0], 600, 450
    for slot in range(6):
        assert sector_map._slider_warp("goes-19", ext, w, h,
                                       ts_override=slot) is not None
        assert sector_map._slider_warp_counts("goes-19", ext, w, h,
                                              ts_override=slot) is not None
    assert sum(proj.points) == w * h, proj.points


def test_loop_workers_starting_together_project_the_view_once(monkeypatch):
    """The loop's four workers start in the same instant and all need the
    same view. One builds it; the others wait for it instead of each paying
    the projection and its peak."""
    proj = _Projections(monkeypatch)
    _fake_blocks(monkeypatch)
    ext, w, h = [-110.0, -70.0, 20.0, 50.0], 900, 700
    go = threading.Barrier(4)
    got = []

    def _frame(slot):
        go.wait(5)
        got.append(sector_map._slider_warp("goes-19", ext, w, h,
                                           ts_override=slot))

    threads = [threading.Thread(target=_frame, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(got) == 4 and all(g is not None for g in got)
    assert sum(proj.points) == w * h, proj.points


def test_the_memoized_warp_draws_what_the_plain_projection_draws(monkeypatch):
    """Same pixels as the whole-grid projection, across the row chunks the
    index is built in, on the full disk, past the limb and on a CONUS scan's
    clip box -- pictures and count planes both."""
    block = _fake_blocks(monkeypatch)
    monkeypatch.setattr(sector_map, "_WARP_INDEX_ROWS", 37, raising=False)
    monkeypatch.setattr(sector_map, "_warp_index_cache", OrderedDict(),
                        raising=False)
    cases = [("goes-19", "full_disk", [-146.5, -3.5, -72.7, 74.5], 300, 309),
             ("goes-18", "full_disk", [-170.0, -50.0, 10.0, 82.0], 301, 180),
             ("goes-19", "conus", [-126.0, -65.0, 23.0, 50.5], 260, 117),
             ("himawari", "full_disk", [123.0, 152.0, 26.4, 49.6], 160, 128)]
    for sat_id, sector, ext, w, h in cases:
        for _ in range(2):                    # built, then served from memo
            pic = sector_map._slider_warp(sat_id, ext, w, h, sector=sector)
            want = _reference_warp(sat_id, sector, ext, w, h, block)
            assert np.array_equal(pic[0], want), (sat_id, sector)
            cnt = sector_map._slider_warp_counts(sat_id, ext, w, h,
                                                 sector=sector)
            want_c, want_ok = _reference_warp(sat_id, sector, ext, w, h,
                                              block, raw=True)
            assert np.array_equal(cnt[0], want_c), (sat_id, sector)
            assert np.array_equal(cnt[1], want_ok), (sat_id, sector)
            cnt[1][:] = False                 # the caller's own copy
        assert 0.1 < float(want_ok.mean()) <= 1.0


def test_building_the_index_view_stays_off_the_old_peak(monkeypatch):
    """The first frame at the 2.3 Mpx index view projected the whole grid in
    one float64 pass: 170-190 MB of temporaries per block. Row by row it is a
    fraction of that."""
    import tracemalloc
    _fake_blocks(monkeypatch)
    monkeypatch.setattr(sector_map, "_warp_index_cache", OrderedDict(),
                        raising=False)
    ext, w, h = [-146.5, -3.5, -72.7, 74.5], 1500, 1543
    frac = sector_map._geos_frac_box("goes-19", ext)
    sector_map._slider_block("goes-19", frac)        # the canvas, up front
    tracemalloc.start()
    try:
        got = sector_map._slider_warp("goes-19", ext, w, h)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert got is not None
    assert peak < 100e6, f"{peak / 1e6:.0f} MB"


# --- each frame is held once, and a deep loop fits a budget -----------------

_SLOTS_10 = [int(time.strftime("%Y%m%d%H%M%S", time.gmtime(1789560000 - 600 * i)))
             for i in range(120)]


def _stamp(slot):
    s = str(slot)
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]} UTC"


class _FakeSlider:
    """fetch_slider_map without tiles: a flat raster per call, of the size
    asked for, at the slot asked for. Each bird paints its own level; every
    raster made is watched through a weak reference."""

    def __init__(self, monkeypatch, levels=None, on_fetch=None):
        import weakref
        self.levels = levels or {}
        self.refs, self.sizes, self.lock = [], [], threading.Lock()

        def _fetch(sat_id, extent, ow, oh, max_tiles=16, product="geocolor",
                   ts_override=None, sector=None, near_ts=None,
                   cache_only=False, keep_going=None):
            if cache_only:
                return None
            slot = ts_override or near_ts or _SLOTS_10[0]
            a = np.full((oh, ow, 4), self.levels.get(sat_id, 128), np.uint8)
            a[..., 3] = 255
            with self.lock:
                self.refs.append(weakref.ref(a))
                self.sizes.append((ow, oh))
                n = len(self.refs)
            if on_fetch is not None:
                on_fetch(n)
            return a, _stamp(slot)

        monkeypatch.setattr(sector_map, "fetch_slider_map", _fetch)
        monkeypatch.setattr(sector_map, "_slider_slots",
                            lambda sat, product, sector, cache_only=False:
                            [] if cache_only else list(_SLOTS_10))

    def alive(self):
        import gc
        gc.collect()
        with self.lock:
            return sum(r() is not None for r in self.refs)


def test_a_plain_loop_lets_each_raster_go_once_its_picture_is_made(
        monkeypatch):
    """With no overlay to add, a frame is turned into its picture as it lands
    and its raster is let go. By the time the last frame of a 12-frame loop is
    being fetched, no more rasters are alive than the loop workers have in
    hand, plus the still.

    Regression: the loop kept every raster until the last one arrived while
    _tick had already built each picture, so a 48-frame loop at the index
    view held about 445 MB of rasters and 445 MB of QImages at once."""
    frames = 12
    m = _SatMapStandIn("goes-19", [-40.0, -10.0, -40.0, -10.0], 160, 120,
                       frames=frames)
    at_last = []
    fake = _FakeSlider(monkeypatch,
                       on_fetch=lambda n: at_last.append(fake.alive())
                       if n == frames + 1 else None)
    token, work = m.build()
    out = work(token)

    assert len(out) == frames
    assert len(fake.refs) == frames + 1           # the still, then the loop
    assert at_last and at_last[0] <= 1 + sector_map._SLIDER_LOOP_WORKERS, \
        at_last
    assert fake.alive() <= 1                      # the still, at most


def test_an_east_west_loop_is_drawn_once_not_again_at_the_end(monkeypatch):
    """GOES-18 is blended into each East+West frame as it lands, so the picture
    made then is the finished frame. The loop ships those pictures instead of
    building a third full set at the end -- and they carry both birds."""
    frames = 6
    ext = [-160.0, -60.0, 10.0, 50.0]
    m = _SatMapStandIn(["goes-19", "goes-18"], ext, 200, 80, frames=frames)
    _FakeSlider(monkeypatch, levels={"goes-19": 60, "goes-18": 220})
    pictures = []
    real = sector_map._qimage_from_array
    monkeypatch.setattr(sector_map, "_qimage_from_array",
                        lambda a: pictures.append(1) or real(a))
    token, work = m.build()
    out = work(token)

    assert len(out) == frames
    assert len(pictures) <= frames + 1, len(pictures)   # the still + the loop
    for fr in out:
        drawn = sector_map._qimage_to_array(fr[0][0][1])
        assert drawn[40, 2, 0] > 180, "the west end is not GOES-18's"
        assert drawn[40, -2, 0] < 100, "the east end is not GOES-19's"


def test_the_loop_budget_leaves_up_to_48_frames_alone_and_shrinks_96():
    assert sector_map._loop_raster(1500, 1543, 12) == (1500, 1543)
    assert sector_map._loop_raster(1500, 1543, 48) == (1500, 1543)
    w, h = sector_map._loop_raster(1500, 1543, 96)
    assert w * h * 4 * 96 <= sector_map._LOOP_BYTES
    assert w < 1500 and abs(w / h - 1500 / 1543) < 0.01
    # and never past the per-frame ceiling, however short the loop
    w, h = sector_map._loop_raster(3000, 2000, 1)
    assert w * h <= sector_map._MAP_MAX_PX


def test_a_deep_loop_warps_on_its_budget_and_its_overlays_follow(monkeypatch):
    """Past the budget every frame of the build -- still, loop and the radar
    overlay laid over them -- is on the one smaller grid, and the strip says
    what the drape was sampled at. An overlay on the panel's grid instead
    would be skipped by _alpha_over as the wrong shape."""
    monkeypatch.setattr(sector_map, "_LOOP_BYTES", 4 << 20)
    frames, ext = 24, [-100.0, -80.0, 30.0, 45.0]
    m = _SatMapStandIn("goes-19", ext, 400, 300, frames=frames)
    m._overlay_radar = True
    fake = _FakeSlider(monkeypatch)
    asked, asked_times = [], []

    def _mrms(extent, ow, oh, n_frames=1, times=None):
        asked.append((ow, oh))
        # The sweeps are asked for the loop's OWN frame times now -- the
        # newest dozen reach back twenty-four minutes, which under a loop
        # this deep is the same echoes on every frame.
        asked_times.append(list(times or ()))
        echo = np.zeros((oh, ow, 4), np.uint8)
        echo[..., 0], echo[..., 3] = 250, 255
        return [(sector_map._ts_to_dt(_stamp(_SLOTS_10[0])), echo)]

    monkeypatch.setattr(sector_map, "fetch_mrms_overlay", _mrms)
    token, work = m.build()
    out = work(token)

    lw, lh = sector_map._loop_raster(400, 300, frames)
    assert (lw, lh) != (400, 300) and lw * lh * 4 * frames <= 4 << 20
    assert set(fake.sizes) == {(lw, lh)}
    # Every ask on the loop's grid: the loop's own pass, and the newest
    # frame's early one that runs alongside the loop (see _early).
    assert asked and set(asked) == {(lw, lh)}, asked
    assert [len(t) for t in asked_times].count(frames) == 1, \
        "the sweeps did not cover the loop"
    assert len(out) == frames
    drawn = sector_map._qimage_to_array(out[-1][0][0][1])
    assert drawn.shape[:2] == (lh, lw)
    assert int(drawn[lh // 2, lw // 2, 0]) == 250, "the echoes were dropped"
    assert out[-1][2][2] == sector_map._res_note(ext, lw)


# --- a Meteosat loop holds what it keeps, not its whole reach ---------------


def _distinct_eumetview(monkeypatch, serves=lambda back: back, cadence=10,
                        on_frame=None):
    """The WMS as test_sat_preview's stub has it -- `serves(back)` is which
    raster the slot `back` cadences before the anchor answers with, so a
    repeat is two slots serving one -- with every raster it hands out watched
    through a weak reference."""
    import datetime as _dt
    import weakref
    anchor = _dt.datetime(2026, 8, 11, 5, 30)
    refs, lock = [], threading.Lock()

    def _raster(slot_ix):
        a = np.zeros((40, 60, 4), np.uint8)
        a[..., :3] = (slot_ix * 7) % 251
        a[..., 3] = 255
        with lock:
            refs.append(weakref.ref(a))
        return a

    def _frame(cfg, extent, w, h, when):
        back = int((anchor - when).total_seconds() // 60) // cadence
        a = _raster(serves(back))
        if on_frame is not None:
            on_frame(refs)
        return a, "MTG-I GeoColour"

    monkeypatch.setattr(sector_map, "_eumetview_frame", _frame)
    monkeypatch.setattr(sector_map, "_eumetview_walk",
                        lambda cfg, e, w, h, sid=None:
                        (_raster(0), anchor, "MTG-I GeoColour"))
    monkeypatch.setattr(sector_map, "_eumetview_cov", {})
    return refs


def test_a_meteosat_loop_stops_walking_once_it_has_its_frames(monkeypatch):
    """A 24-frame Meteosat loop reaches 35 slots back to make its count up out
    of distinct rasters. When every slot is distinct it needs 25 of them, and
    it holds no more than that plus the few in flight -- not all 36.

    Regression: the whole reach was fetched and held before one repeat was
    dropped: 60 full rasters for a 48-frame loop, about 600 MB on the Africa
    view."""
    import gc
    n, workers = 24, sector_map._EUMETVIEW_LOOP_WORKERS
    peak = [0]

    def _watch(refs):
        gc.collect()
        peak[0] = max(peak[0], sum(r() is not None for r in refs))

    refs = _distinct_eumetview(monkeypatch, on_frame=_watch)
    fr = sector_map.fetch_map_imagery_loop("meteosat-0deg", [-20, 50, -35, 35],
                                           700, 370, num_frames=n)
    assert len(fr) == n
    assert len({f[1] for f in fr}) == n
    fetched = len(refs) - 1                        # less the anchor
    reach = min(sector_map._EUMETVIEW_LOOP_REACH * n, n + 12) - 1
    assert fetched <= n + workers < reach, (fetched, reach)
    assert peak[0] <= n + 1 + workers, peak[0]


def test_a_meteosat_loop_that_stops_early_still_stamps_the_earliest_slot(
        monkeypatch):
    """Stopping early must not cut the oldest kept frame's run of repeats
    short. Five frames wanted; the fifth raster answered two slots, 04:50 and
    04:40, and the first slots fetched together end on 04:50 with five
    distinct rasters in hand. The walk goes on until a sixth proves that run
    is over, so the frame is stamped 04:40, when its imagery is from."""
    _distinct_eumetview(monkeypatch,
                        serves=lambda back: back if back < 5 else back - 1)
    fr = sector_map.fetch_map_imagery_loop("meteosat-0deg", [-20, 50, -35, 35],
                                           700, 370, num_frames=5)
    stamps = [f[1][11:16] for f in fr]
    assert stamps == ["04:40", "05:00", "05:10", "05:20", "05:30"], stamps


def test_the_meteosat_raster_is_asked_for_on_the_slider_grid():
    """A composite blends its Meteosat half into its GOES half pixel for pixel,
    and declines two grids that differ -- so the WMS is asked for the raster
    size fetch_slider_map would warp to, past the megapixel ceiling too."""
    # Every map this app draws: the index views are 1500 wide, a drilled-in
    # frame 1200, and nothing is wider than the WMS's own 2048 per side.
    for w, h in ((1500, 1699), (1500, 852), (1200, 1920), (1500, 1543),
                 (300, 200)):
        assert (sector_map._eumetview_clamp(w, h)
                == sector_map._fit_raster(w, h, sector_map._MAP_MAX_PX)), (w, h)
    w, h = sector_map._eumetview_clamp(1500, 1699)
    assert w * h <= sector_map._MAP_MAX_PX


def test_the_row_by_row_digest_is_the_whole_raster_digest():
    import hashlib
    a = np.random.default_rng(1).integers(0, 256, (37, 53, 4), dtype=np.uint8)
    whole = hashlib.md5(np.ascontiguousarray(a[..., :3]).tobytes()).hexdigest()
    assert sector_map._rgb_digest(a) == whole
    b = a.copy()
    b[..., 3] = 0                                   # alpha is not the picture
    assert sector_map._rgb_digest(b) == whole


def test_the_newest_frame_gets_its_lightning_before_the_loop_lands(
        monkeypatch):
    """The loop's overlays wait for the whole loop (they are chosen by the
    frames' own times), which on a deep loop left the lightning switch doing
    visibly nothing for a couple of minutes. The newest frame's time is known
    as soon as the still lands, so its flashes are fetched alongside the loop
    -- on the LOOP's window, so it does not change look when the full pass
    redraws it -- and that frame is redrawn while the loop is still coming.
    """
    w, h = 64, 48
    ext = [-100.0, -80.0, 25.0, 40.0]
    m = _SatMapStandIn("goes-19", ext, w, h, frames=48)
    m._overlay_glm = True
    newest = _STAMPS[-1]
    when = sector_map._ts_to_dt(newest)
    monkeypatch.setattr(
        sector_map, "fetch_map_imagery_multi",
        lambda *a, **k: (None if k.get("cache_only") else
                         (np.full((h, w, 4), 90, np.uint8), newest,
                          "GeoColor", None)))
    asked, early_drawn = [], threading.Event()
    flash = {"lon": np.array([-90.0]), "lat": np.array([32.0]),
             "time": np.array([np.datetime64(when.replace(tzinfo=None), "ns")
                               - np.timedelta64(5, "s")])}

    def _glm(bird, times, extent=None, window_s=None, budget=None,
             keep_going=None):
        asked.append((list(times), window_s))
        return flash, window_s

    monkeypatch.setattr(sector_map, "fetch_glm_flashes_loop", _glm)
    real_emit = m._emit_imagery

    def _emit(pairs, caption, token):
        real_emit(pairs, caption, token)
        if any("GLM flash" in p[1] for p in pairs):
            early_drawn.set()

    m._emit_imagery = _emit

    def _loop(ids, extent, ow, oh, product=None, num_frames=6,
              cache_only=False, progress=None, reuse=(), hold=None, **_k):
        if cache_only:
            return []
        # The loop does not land until the newest frame has its flashes.
        assert early_drawn.wait(10), "no lightning before the loop landed"
        return [(np.full((h, w, 4), 40 + i, np.uint8), ts, "GeoColor", None)
                for i, ts in enumerate(_STAMPS)]

    monkeypatch.setattr(sector_map, "fetch_map_imagery_loop_multi", _loop)
    token, work = m.build()
    frames = work(token)
    assert len(frames) == 4
    first_times, first_window = asked[0]
    assert first_times == [when]
    assert first_window == sector_map.glm_window_for([None] * 48)
    # and the finished loop's own pass still covers every frame
    assert len(asked[-1][0]) == 4
    assert "GLM flash" in frames[-1][1]
