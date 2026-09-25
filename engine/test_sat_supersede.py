"""The satellite map's builds, counted end to end through the real panel.

Every change of product, bird, region or sector starts a map build in
_MapImageryMixin._start_imagery, and a build is a whole loop off a shared
public service. Two ways that went wrong, and both only show when builds are
COUNTED: a build nobody is waiting for any more kept downloading to the end
(nine were caught at once in one session at 15.6 GB), and a launch with a saved
loop depth started the same loop twice.

test_sat_preview drives the worker by hand. These go through the real
SatSectorMapPanel -- the debounce, the deferred gate, _start_imagery's thread,
the token check and _on_imagery_ready -- with only SLIDER's disk and network
stubbed, so a refactor that drops `keep_going` from any fetch layer, or leaves
a banked loop depth standing after a build answered it, fails here.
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
import io
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np                                         # noqa: E402
import pytest                                              # noqa: E402
from PyQt6.QtGui import QColor, QImage                     # noqa: E402
from PyQt6.QtWidgets import QApplication                   # noqa: E402

import sector_map                                          # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_BIRD = "GOES-East (GOES-19)"
_SATS = {_BIRD: {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "SPC: Southeast": "composite_se",
}}}
# Ten-minute full-disk slots, newest first, the way the service lists them.
_SLOTS = [int(time.strftime("%Y%m%d%H%M%S",
                            time.gmtime(1789560000 - 600 * i)))
          for i in range(120)]

_kept = []          # panels outlive their test; Qt deletes them at exit


class _Slider:
    """SLIDER with an empty disk and a network that serves a flat gray tile
    for every request, `delay_s` apiece. A product in `held` answers that many
    requests and parks every one after them on `release`, which is how a test
    catches a build mid-download."""

    def __init__(self, monkeypatch, delay_s=0.0):
        import collections
        from PIL import Image as PILImage
        # Paletted, the way SLIDER ships band imagery: the thermal bands read
        # the palette index as counts, and an RGB tile sends them back for the
        # same URL in color -- a second request per frame no real tile costs.
        b = io.BytesIO()
        tile = PILImage.fromarray(np.full((678, 678), 128, np.uint8), "P")
        tile.putpalette([v for i in range(256) for v in (i, i, i)])
        tile.save(b, "PNG")
        png = b.getvalue()
        self.gets = collections.Counter()           # product -> requests
        self.lock = threading.Lock()
        self.held = {}                              # product -> free requests
        self.release = threading.Event()
        slider = self

        class _Resp:
            status_code = 200
            headers = {"Content-Type": "image/png"}
            content = png

        class _Session:
            def get(self, url, timeout=None, **_k):
                product = url.split("/")[-4]
                with slider.lock:
                    slider.gets[product] += 1
                    park = slider.gets[product] > slider.held.get(product, 1e9)
                if park:
                    slider.release.wait(30)
                if delay_s:
                    time.sleep(delay_s)
                return _Resp()

        session = _Session()
        monkeypatch.setattr(sector_map, "_slider_http", lambda: session)
        monkeypatch.setattr(sector_map, "_slider_disk_read", lambda url: None)
        monkeypatch.setattr(sector_map, "_slider_disk_write",
                            lambda url, blob: None)
        monkeypatch.setattr(sector_map, "_slider_slots",
                            lambda sat, product, sector, cache_only=False:
                            [] if cache_only else list(_SLOTS))
        monkeypatch.setattr(sector_map, "_slider_tiles",
                            type(sector_map._slider_tiles)())
        monkeypatch.setattr(sector_map, "_slider_tile_px", {})

    def count(self, product):
        with self.lock:
            return self.gets[product]


class _Panel(sector_map.SatSectorMapPanel):
    """The real panel, recording every build it starts and every delivery."""

    def _start_meso_fetch(self, bird):
        pass                                # S3 floater lookups: not here

    def _start_imagery(self, worker, loading="Loading current imagery…"):
        builds = self.__dict__.setdefault("builds", [])

        def _counted(token, _worker=worker):
            builds.append((token, threading.current_thread()))
            return _worker(token)
        return super()._start_imagery(_counted, loading)

    def _emit_imagery(self, pairs, caption, token):
        self.__dict__.setdefault("emitted", []).append(
            (token, time.monotonic()))
        return super()._emit_imagery(pairs, caption, token)


@pytest.fixture
def quiet_basemap(monkeypatch):
    """No cartopy: the basemap under the drape is not what is counted here."""
    def _fake(path, extent, ppd, lines=False):
        im = QImage(8, 8, QImage.Format.Format_ARGB32)
        im.fill(QColor(0, 0, 0, 0) if lines else QColor("#123456"))
        os.makedirs(os.path.dirname(path), exist_ok=True)
        im.save(path, "PNG")
        return path
    monkeypatch.setattr(sector_map, "_ensure_basemap_png", _fake)


def _spin(seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.005)


def _spin_until(cond, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def _panel(frames, product=None):
    """A hidden panel, as the tab builds it, on a small raster: the whole disk
    at 240 px is one zoom-0 tile a frame, so a frame is one request."""
    p = _Panel(None, _SATS, _BIRD)
    _kept.append(p)
    p._geo_panel.width = p._geo_panel.height = 240
    p._num_frames = frames
    if product:
        # Through the debounce, the way the card's combo does it: the build
        # queued at construction was for the default view.
        p.set_product(product)
        _spin(p._DEBOUNCE_MS / 1000.0 + 0.1)
    return p


def _retire(p):
    """Stop whatever the panel still has running before the stubs come off:
    a build that outlived its test would reach the real SLIDER."""
    p._alive = False
    for _token, thread in p.__dict__.get("builds", []):
        thread.join(30)
    _spin(0.05)


def _threads_alive(p):
    return [tok for tok, th in p.__dict__.get("builds", []) if th.is_alive()]


# --- a superseded build stops ------------------------------------------------


def test_a_product_change_stops_the_build_it_replaced(monkeypatch,
                                                      quiet_basemap):
    """The reader picks another channel while a 12-frame loop is still coming
    in. The loop they left stops asking for tiles, its worker ends, and only
    the build they switched to reaches the map.

    Parked, not raced: after the still and two frames the old channel's
    tiles wait on an Event, so its build is caught mid-loop with a request on
    every loop worker, the product changes through the real debounce, and only
    then are its requests let go."""
    net = _Slider(monkeypatch, delay_s=0.005)
    net.held["band_02"] = 3
    p = _panel(frames=12, product="2")
    try:
        p.warm()                                   # boot: build 1, Red Visible
        workers = sector_map._SLIDER_LOOP_WORKERS
        assert _spin_until(lambda: net.count("band_02") >= 3 + workers, 30), \
            "the first build never got going"
        first = p.builds[0]
        p.set_product("9")                         # Mid-Level WV, debounced
        assert _spin_until(lambda: len(p.builds) >= 2, 10), \
            "the product change never started a build"
        second = p.builds[1]
        assert second[0] > first[0]
        parked = net.count("band_02")
        released_at = time.monotonic()
        net.release.set()                          # the old tiles come back

        first[1].join(10)
        assert not first[1].is_alive(), \
            "the superseded build kept running after its tiles came back"
        # No new request after the ones already on the wire. A full loop is a
        # still and twelve frames, one tile each.
        assert net.count("band_02") == parked < 13, dict(net.gets)

        assert _spin_until(lambda: not second[1].is_alive(), 60)
        _spin(0.2)                                 # deliver the queued drapes
        assert _threads_alive(p) == []
        # The new loop, whole: twelve slots, the newest shared with its still.
        assert net.count("band_09") == 12
        # The old build handed nothing over once it was replaced, and the loop
        # on screen is the new channel's, all twelve frames.
        late = [tok for tok, at in p.__dict__.get("emitted", [])
                if tok == first[0] and at >= released_at]
        assert late == []
        assert len(p._anim_frames) == 12
        assert all("Mid-Level WV" in fr[1] for fr in p._anim_frames)
    finally:
        net.release.set()
        _retire(p)


# --- a banked loop depth is spent once ---------------------------------------


def test_a_saved_loop_depth_builds_the_loop_once_at_boot(monkeypatch,
                                                         quiet_basemap):
    """Launch order: the rail pushes the saved depth into the hidden panel,
    the splash warms it, then the tab shows it. One build, at that depth.

    Regression: set_loop_shape banked the depth for the next show, warm()
    started the loop at it without spending the ask, and the first show
    started the same loop again beside it -- two 48-frame builds on every
    launch with a depth other than the panel's 12."""
    net = _Slider(monkeypatch)
    p = _panel(frames=12)
    try:
        p.set_loop_shape(frames=24)                # _push_loop_to_maps, hidden
        assert p._loop_dirty is True
        p.warm()                                   # prewarm_imagery
        assert _spin_until(lambda: len(p.__dict__.get("builds", [])) >= 1, 10)
        p.resize(900, 700)
        p.show()                                   # _layout_web_tabs
        _spin(0.5)
        assert len(p.builds) == 1, [t for t, _ in p.builds]
        assert _spin_until(lambda: _threads_alive(p) == [], 60)
        _spin(0.2)
        assert len(p._anim_frames) == 24, "the one build was not the deep one"
        assert net.count("geocolor") <= 25 + 1
    finally:
        _retire(p)


def test_a_first_show_that_starts_the_build_spends_the_banked_depth(
        monkeypatch, quiet_basemap):
    """The other door in: no splash, so the first show is what flushes the
    deferred build. Tabbing away and back a moment later must not fetch the
    loop that just landed all over again."""
    _Slider(monkeypatch)
    p = _panel(frames=12)
    try:
        p.set_loop_shape(frames=24)
        p.resize(900, 700)
        p.show()                                   # flushes the pending build
        assert _spin_until(lambda: len(p.__dict__.get("builds", [])) >= 1, 10)
        assert _spin_until(lambda: _threads_alive(p) == [], 60)
        p.hide()
        _spin(0.05)
        p.show()
        _spin(0.3)
        assert len(p.builds) == 1, [t for t, _ in p.builds]
    finally:
        _retire(p)
