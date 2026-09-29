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
    assert sector_map.bird_preview_is_slow("Composite: GOES+Meteosat")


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


def test_conus_sector_geometry():
    """The 5-minute CONUS/PACUS pyramid is square on the scan's WIDTH, with the
    scan centred in it — get this wrong and the drape slides off the coast."""
    for sat in ("goes-19", "goes-18"):
        view = sector_map._slider_view(sat, "conus")
        x0, x1, yb, yt = view["clip"]
        assert view["side"] == x1 - x0                  # square on the width
        assert yt - yb < view["side"]                   # 2500 x 1500, not square
        # the scan sits in the middle of the square, so the padding is even
        assert abs((view["top"] - yt) - (yb - (view["top"] - view["side"]))) < 1.0
        assert view["left"] == x0

    # No sub-disk sector for the birds that don't scan one.
    assert sector_map._slider_view("himawari", "conus") is None
    # The full disk keeps its old geometry: the limb is the only edge.
    fd = sector_map._slider_view("goes-19")
    assert fd["clip"] is None and fd["side"] == -2 * fd["left"]


def test_the_index_map_is_framed_to_the_whole_disk():
    """A bird's index page frames the disk it can see, not a crop of it.

    Framed to the sector boxes alone, Himawari-9 came out 85.5E-182.5E: a tall
    slice through the middle of its own disk, with the western Pacific east of
    182.5E off the map entirely. The frame edge has to land where the drawn
    disk ends — at _LIMB_TRIM of the SCAN radius, which is nowhere near
    _LIMB_TRIM of the ground. Geometry only, no tiles fetched."""
    from pyproj import Proj

    for sat in ("goes-19", "goes-18", "himawari", "meteosat-0deg", "meteosat-9"):
        meta = sector_map._SLIDER_GEO[sat]
        w, e, s, n = sector_map.geo_disk_extent(sat)
        assert abs((w + e) / 2 - meta["lon"]) < 1e-6      # centred on the bird
        assert abs(n + s) < 1e-6                          # and on the equator
        # 71.5 deg of ground east-west, not the 8.7 deg of scan angle — and
        # 1.2 deg taller than that, which is the ellipsoid, not a typo.
        assert 71.0 < (e - w) / 2 < 72.0
        assert 1.0 < (n - s) / 2 - (e - w) / 2 < 1.4

        # Every edge midpoint sits on the trimmed limb the warp draws out to,
        # so the disk meets the frame N/S/E/W with no dead ring and no clip.
        p = Proj(proj="geos", h=sector_map._SLIDER_H, lon_0=meta["lon"],
                 sweep=meta["sweep"], ellps="WGS84")
        X = sector_map._SLIDER_H * meta["half"]
        for lon, lat in ((e, 0.0), (w, 0.0), (meta["lon"], n), (meta["lon"], s)):
            gx, gy = p(lon, lat)
            r = (gx * gx + gy * gy) ** 0.5
            assert r <= X                                  # inside the limb
            assert abs(r - sector_map._LIMB_TRIM * X) < 0.001 * X


def test_index_frame_keeps_a_sector_that_runs_past_the_limb():
    """The disk sets the frame and the boxes ride on it — but a box reaching
    over the horizon (GOES-East's Arctic sectors) grows the frame rather than
    falling off the map. The composites keep their union: they are drawn from
    two disks, and their sectors deliberately reach past either limb."""
    D = sector_map.SatSectorMapDialog
    ext = sector_map.load_sat_extents()

    def geo_for(bird, sats):
        return {key: (label, ext[key])
                for label, key in sats[bird]["sectors"].items()
                if ext.get(key) is not None and not sector_map._is_side_sector(key)}

    sats = sector_map.load_gui_satellites()
    geo = geo_for("GOES-East (GOES-19)", sats)
    disk = sector_map.geo_disk_extent("goes-19")
    frame = D._index_extent("GOES-East (GOES-19)", geo)
    assert frame[0] == disk[0] and frame[1] == disk[1]
    assert frame[3] > disk[3]                       # north to hold the Arctic
    assert frame[3] == max(b[3] for _, b in geo.values()) + 2.5
    for _key, (_label, box) in geo.items():         # nothing left off the map
        assert frame[0] <= box[0] and box[1] <= frame[1]
        assert frame[2] <= box[2] and box[3] <= frame[3]

    comp = "Composite: GOES East+West"
    if comp in sats:
        cgeo = geo_for(comp, sats)
        assert D._index_extent(comp, cgeo) == D._auto_extent(cgeo)


def test_conus_cover_and_sector_pick():
    """A US map goes to the 5-minute scan; anything the scan doesn't reach
    stays on the 10-minute full disk."""
    us = [-129.0, -63.0, 20.0, 54.0]
    assert sector_map._conus_cover("goes-19", us) > 0.8
    assert sector_map._conus_cover("goes-19", [-90.0, -60.0, -30.0, -5.0]) < 0.1
    assert sector_map._conus_cover("himawari", [120.0, 160.0, 5.0, 35.0]) == 0.0

    # Pin the slot lists so the pick is decided offline.
    key = ("goes-19", "geocolor", "conus")
    sector_map._slider_times[key] = (time.monotonic(), [20260806105117])
    assert sector_map._slider_pick_sector("goes-19", us)[0] == "conus"
    assert sector_map._slider_pick_sector(
        "goes-19", [-90.0, -60.0, -30.0, -5.0])[0] == "full_disk"

    # A product the sector doesn't publish falls back rather than 404-ing a
    # whole tile block per frame.
    sector_map._slider_times[("goes-19", "band_99", "conus")] = (time.monotonic(), [])
    assert sector_map._slider_pick_sector("goes-19", us, "band_99")[0] == "full_disk"
    sector_map._slider_times.clear()


# --- one clock per loop -------------------------------------------------------
# GOES-18's floater on Polo, 2026-09-29: 63% inside PACUS. Its loop stepped on
# PACUS's five minutes and filled the rest off the ten-minute full disk, so
# that 37% held for a frame and jumped -- "some clouds move smoother than
# others".
_POLO = [-119.2, -104.2, 18.8, 33.8]
_CONUS_SLOTS = [20260929105117, 20260929104617, 20260929104117,
                20260929103617, 20260929103117, 20260929102617]
_DISK_SLOTS = [20260929105020, 20260929104020, 20260929103020,
               20260929102020, 20260929101020, 20260929100020]


def _stamp_of(slot):
    s = str(slot)
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]} UTC"


def _two_clocks(monkeypatch, conus_products=None):
    """SLIDER offline on its two clocks: the CONUS/PACUS pyramid every five
    minutes, the full disk every ten. Every map fetch is drawn flat and
    recorded as (bird, sector, slot); a mate asked `near_ts` gets its sector's
    nearest slot, the way fetch_slider_map picks one."""
    drawn = []

    def _slots(sat, pid, sector, cache_only=False):
        if sector == "conus":
            if conus_products is not None and pid not in conus_products:
                return []
            return list(_CONUS_SLOTS)
        return list(_DISK_SLOTS)

    def _map(sat_id, extent, ow, oh, product=None, ts_override=None,
             sector=None, near_ts=None, **_k):
        slot = ts_override
        if slot is None and near_ts is not None:
            want = dt.datetime.strptime(str(near_ts)[:12], "%Y%m%d%H%M")
            slot = min(_slots(sat_id, product, sector),
                       key=lambda t: abs((dt.datetime.strptime(
                           str(t)[:12], "%Y%m%d%H%M") - want).total_seconds()))
        drawn.append((sat_id, sector, slot))
        a = np.full((oh, ow, 4), 128, np.uint8)
        return a, _stamp_of(slot)

    monkeypatch.setattr(sector_map, "_slider_slots", _slots)
    monkeypatch.setattr(sector_map, "fetch_slider_map", _map)
    monkeypatch.setattr(sector_map, "_deparallax_set", lambda *a, **k: None)
    return drawn


def test_a_loop_crossing_the_5_minute_scan_runs_on_the_full_disk(monkeypatch):
    """Every part of every frame is one scan: a map the 5-minute scan only
    partly covers loops on the full disk everywhere, never five-minute frames
    with a ten-minute strip held for two of them."""
    drawn = _two_clocks(monkeypatch)
    assert 0.55 < sector_map._conus_cover("goes-18", _POLO) < 0.985
    loop = sector_map.fetch_map_imagery_loop_multi(
        ["goes-18"], _POLO, 64, 48, "204", num_frames=4,
        progress=lambda *a: None)
    assert len(loop) == 4
    assert {s for _b, s, _t in drawn} == {"full_disk"}, drawn
    assert sorted(t for *_x, t in drawn) == sorted(_DISK_SLOTS[:4])


def test_a_loop_inside_the_5_minute_scan_keeps_it(monkeypatch):
    """The other side: a map the scan covers end to end still loops on its
    five minutes -- and with no full-disk fill in any frame."""
    drawn = _two_clocks(monkeypatch)
    texas = sector_map.load_sat_extents()["texas"]
    loop = sector_map.fetch_map_imagery_loop_multi(
        ["goes-19"], texas, 64, 48, "204", num_frames=4,
        progress=lambda *a: None)
    assert len(loop) == 4
    assert {s for _b, s, _t in drawn} == {"conus"}, drawn
    assert sorted(t for *_x, t in drawn) == sorted(_CONUS_SLOTS[:4])


def test_loop_plan_puts_a_composite_on_one_clock(monkeypatch):
    """Each bird's share of a composite is judged against its OWN 5-minute
    scan -- GOES-East CONUS and GOES-West PACUS scan on the same minutes."""
    _two_clocks(monkeypatch, conus_products={"fb_sandwich", "geocolor"})
    ext = sector_map.load_sat_extents()
    E, W = "goes-19", "goes-18"
    # Both shares inside their own scans: both birds, five minutes.
    assert sector_map.loop_plan([E, W], ext["composite_rockies"], "204") \
        == ([E, W], "conus")
    # GOES-West paints a crossover sliver PACUS does not reach, and CONUS
    # covers the whole box: GOES-East alone, five minutes.
    assert sector_map.loop_plan([E, W], ext["composite_texas"], "204") \
        == ([E], "conus")
    # Neither: both birds, both full disks.
    assert sector_map.loop_plan([E, W], ext["composite_conus"], "204") \
        == ([E, W], "full_disk")
    # A Meteosat share is never on a five-minute clock.
    assert sector_map.loop_plan([E, "meteosat-0deg"], [-80, 10, 0, 50],
                                "geocolor")[1] == "full_disk"
    # A product the CONUS pyramid does not carry cannot loop on it.
    assert sector_map.loop_plan([E], ext["texas"], "band_99") \
        == ([E], "full_disk")
    # No SLIDER bird, no sector to pin.
    assert sector_map.loop_plan(["meteosat-9"], [30, 90, -30, 30]) \
        == (["meteosat-9"], None)


def test_a_composite_loop_draws_both_birds_off_one_sector(monkeypatch):
    """The mate is asked on the loop's sector, at the loop's own minute --
    GOES-West's share of the CONUS composite used to ride the full disk under
    GOES-East's five-minute frames. The hover readout reads the same scans."""
    drawn = _two_clocks(monkeypatch)
    ext = sector_map.load_sat_extents()["composite_conus"]
    loop = sector_map.fetch_map_imagery_loop_multi(
        ["goes-19", "goes-18"], ext, 64, 48, "204", num_frames=3,
        progress=lambda *a: None)
    assert len(loop) == 3
    assert {b for b, _s, _t in drawn} == {"goes-19", "goes-18"}
    assert {s for _b, s, _t in drawn} == {"full_disk"}, drawn
    east = sorted(t for b, _s, t in drawn if b == "goes-19")
    west = sorted(t for b, _s, t in drawn if b == "goes-18")
    assert east == west == sorted(_DISK_SLOTS[:3])

    del drawn[:]
    got = sector_map.fetch_map_values(["goes-19", "goes-18"], ext, 64, 48,
                                      "13", _stamp_of(_DISK_SLOTS[1]))
    assert got is not None
    assert drawn and {s for _b, s, _t in drawn} == {"full_disk"}, drawn
    assert {t for *_x, t in drawn} == {_DISK_SLOTS[1]}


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
    panel._cache_frame(key, qimg, "GOES-East · IR 13",
                       ("GOES-East · Clean IR", "2026-08-06 22:30 UTC"))

    cached = panel._cached_frame(key)
    assert cached is not None
    img, cap, bar = cached
    assert cap == "GOES-East · IR 13"
    assert img.width() == 100
    # The data bar rides the cache, so the bridge still put up while the loop
    # refetches carries the same strip the loop will.
    assert bar == ("GOES-East · Clean IR", "2026-08-06 22:30 UTC")

    # A frame cached without one is still a hit; it just has no strip.
    panel._cache_frame("bare", qimg, "cap")
    assert panel._cached_frame("bare")[2] is None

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


def test_the_auto_refresh_waits_for_the_build_still_in_flight():
    """The five-minute tick leaves a build that is still running alone.

    Regression: the tick's only guard was a gap measured from when the last
    fetch STARTED, and a 96-frame composite outlasts the tick -- so a second
    build started beside it. Now that a new build cancels the one before it,
    the same tick would throw a long loop away every five minutes, forever."""
    import threading
    panel = DummyImageryPanel()
    panel.isVisible = lambda: True
    refreshes = []
    panel._refresh_imagery = lambda force=False, **_k: refreshes.append(force)
    release = threading.Event()
    before = threading.active_count()
    panel._start_imagery(lambda token: release.wait(10) and ([], "done"))
    # A long loop: it started well over the minimum gap ago.
    panel._last_preview_at = time.monotonic() - 10 * panel._AUTO_MIN_GAP_S
    panel._auto_refresh()
    assert refreshes == [], "the tick started over on a build still running"

    panel._img_sig.ready.disconnect()     # nothing here to drape it on
    release.set()
    deadline = time.monotonic() + 10
    while threading.active_count() > before and time.monotonic() < deadline:
        time.sleep(0.01)
    panel._auto_refresh()
    assert refreshes == [True], "the tick did nothing once the build was done"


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

    # Nudge the speed
    assert controls.lbl_fps.text() == "10 fps"
    controls.btn_fps_down.click()
    assert controls.fps == 9 and controls.lbl_fps.text() == "9 fps"
    controls.btn_fps_up.click()
    assert controls.fps == 10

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


def test_the_drilled_in_frame_is_sharper_than_the_level_above_it():
    """The framing arithmetic behind the drill-in, on its own.

    The point of reframing on one box is RESOLUTION, not magnification: the
    region views run at 24 px/deg while SLIDER's deepest CONUS tiles are the
    2 km ABI grid (~55 px/deg) and RainViewer's are about 1 km, so a sector-sized
    frame has to come out well above 24 or the drill-in bought nothing."""
    box = [-88.0, -79.5, 24.0, 31.5]                # Florida, 8.5 x 7.5 deg
    frame = sector_map.zoom_frame(box)
    assert frame[0] < box[0] and frame[1] > box[1]   # padded on every side
    assert frame[2] < box[2] and frame[3] > box[3]
    assert sector_map._box_frac_inside(box, frame) == 1.0
    ppd = sector_map.zoom_ppd(frame)
    assert ppd > 24.0                                # sharper than the region
    assert ppd <= sector_map._ZOOM_PPD_CEIL          # and capped

    # Clamped off the poles and the dateline, like the region frames.
    polar = sector_map.zoom_frame([170.0, 179.5, 78.0, 84.8])
    assert polar[1] <= 179.9 and polar[3] <= 85.0

    # A box that IS the frame is declined -- drilling in would spend a loop's
    # worth of requests to hand back the picture already on screen.
    assert not sector_map.zoom_is_worth_it([-100.0, -80.0, 30.0, 40.0],
                                          [-101.0, -79.0, 29.5, 40.5])
    assert sector_map.zoom_is_worth_it(box, [-126.0, -62.0, 21.0, 53.0])


def test_a_pick_drills_into_the_zone():
    """A click on this map is a look, never a render order, so it drills into
    the zone that was clicked: reframed on that sector's own box, with the loop
    refetched there. Lighting a Florida-sized box inside a CONUS-wide frame
    left the sector you asked about a couple hundred pixels wide on a map that
    never moved.

    There used to be a Generate-on-pick checkbox that made the click a render
    order instead, and armed, nothing moved. It went with the rail's Generate
    button -- Generate is a press on the map's own ⤓ now, so a pick has only
    the one meaning left.

    Offline here: the rebuild and its framing are what this pins, and the fetch
    it kicks off is deferred (the panel has never been shown)."""
    panel = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(panel)
    # Stand in for the GUI: a pick goes out to the card's combos, which sync
    # straight back into the panel. Wired here because the walk that sync does
    # (and skips mid-pick) is part of what this pins.
    panel._on_picked_cb = lambda info: panel.show_sector(info["key"],
                                                         info["label"])
    panel.show_sector("composite_conus", "CONUS")   # the page that draws them
    region_ppd = panel._geo_panel.ppd
    assert panel._zoom is None

    panel.on_pick("composite_se", "SPC: Southeast")
    assert panel._zoom[0] == "composite_se"
    box = panel.extents["composite_se"]
    assert panel._geo_panel.extent == sector_map.zoom_frame(box)
    assert panel._geo_panel.ppd > region_ppd        # the whole point
    # The sector the frame IS is no longer a box on it: as a target it only ever
    # lit the box you were standing in, and on a frame that is 86% one sector it
    # swallowed the cursor everywhere. Nor is its edge drawn any more — over
    # live imagery a rectangle inside the frame reads as something IN the
    # weather. What says where you are is the graticule.
    assert panel._box_item("composite_se") is None
    assert not panel._geo_panel._grat_items[1].path().isEmpty()
    # It still counts as shown by this page, which is what keeps a sync from
    # bouncing straight back out of the frame.
    assert panel._drawn_keys == {"composite_se"}
    assert panel._region == "CONUS"                 # the level above is intact
    assert "drilled in" in panel.crumb.text()
    assert panel.back_btn.text() == "← CONUS"
    assert "drilled in" in panel.preview_cap.text()

    # The combo moving to a sector this frame doesn't draw steps back out to the
    # page that does, rather than lighting a box off screen.
    panel.show_sector("composite_ne", "SPC: Northeast")
    assert panel._zoom is None and panel._region == "CONUS"

    # Back walks the levels: drilled-in frame -> region -> index.
    panel.on_pick("composite_se", "SPC: Southeast")
    assert panel._zoom is not None
    panel.go_back()
    assert panel._zoom is None and panel._region == "CONUS"
    panel.go_back()
    assert panel._region is None

    # No box to drill into (a full disk, a floater that isn't scanning): the
    # map says so instead of reframing on a guess.
    panel.show_sector("composite_conus", "CONUS")
    panel.on_pick("goes_east_fd", "Full Disk")
    assert panel._zoom is None
    assert "no fixed box" in panel.preview_cap.text()


def test_a_pick_with_no_frame_to_drill_into_magnifies_what_is_drawn():
    """The fallback under the drill-in. A box that is most of the map already is
    declined by enter_zoom -- refetching it would spend a whole loop to hand
    back the same picture -- so the pick magnifies the frames already draped
    instead: a view transform, no fetch, animation still stepping, Fit the way
    back out."""
    panel = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(panel)
    panel.show_sector("composite_se", "SPC: Southeast")
    panel.on_pick("composite_se", "SPC: Southeast")   # drill in
    assert panel._zoom is not None
    assert panel.view._fitted                         # the frame IS the sector

    # Picking it AGAIN from inside its own frame: nothing to drill, and the box
    # fills the frame, so this is the magnify path declining to do anything
    # silly rather than refetching.
    before = panel._geo_panel.extent
    panel.on_pick("composite_se", "SPC: Southeast")
    assert panel._geo_panel.extent == before

    # And on a page where the pick has a box that is only part of the map, but
    # no frame of its own to fetch (a live floater), the view magnifies.
    panel.go_back()
    rect = panel._box_item("composite_se").sceneBoundingRect()
    assert panel.view.zoom_to_rect(rect)
    assert not panel.view._fitted
    seen = panel.view.mapToScene(panel.view.viewport().rect()).boundingRect()
    assert seen.contains(rect.center())
    assert seen.width() < panel.scene.itemsBoundingRect().width()


def test_the_frame_on_screen_bridges_the_refetch():
    """Reframing the map used to blank it for as long as the fetch took, which
    for a click that means "show me that zone" reads as the click having broken
    something. So the frame that was up is cropped into the new one and draped
    immediately, and the caption owns up to being a stand-in.

    Its identity is checked, not just its geometry: a bird or product switch
    reframes too, and the old sky must not stand in for the new one."""
    panel = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(panel)
    panel.show_sector("composite_conus", "CONUS")
    src = panel._geo_panel
    img = QImage(600, 300, QImage.Format.Format_RGBA8888)
    img.fill(QColor(10, 200, 250))
    panel._anim_frames = [([(src, img)], "GOES · GeoColor · 05:00 UTC",
                           ("GOES · GeoColor", "05:00 UTC"))]
    panel._anim_idx = 0

    panel.on_pick("composite_se", "SPC: Southeast")
    drilled = panel._geo_panel
    assert drilled is not src
    assert drilled._img_qimg is not None            # weather, not a blank map
    # Cropped to the ground the new frame covers, not stretched from the whole
    # old one: the crop is as much narrower than 600 px as the frame is than the
    # region it came out of.
    want = round(600 * (drilled.extent[1] - drilled.extent[0])
                 / (src.extent[1] - src.extent[0]))
    assert abs(drilled._img_qimg.width() - want) <= 2
    assert "refetching" in panel.preview_cap.text()

    # A product switch between the capture and the drape retires the stand-in.
    panel.go_back()
    panel._anim_frames = [([(panel._geo_panel, img)], "cap", None)]
    panel._anim_idx = 0
    panel._capture_bridge()
    panel.set_product("14", refresh=False)
    assert not panel._drape_bridge(panel._geo_panel)


def test_a_radar_pick_drills_into_the_cell_that_was_clicked():
    """Same rule on the radar side, where the smaller zone is usually a
    sub-sector cell. Those route through the custom-extent path (picked_key is
    '__custom__', the box rides picked_extent), so the drill-in has to work off
    the extent rather than off a key with a box in the catalog."""
    panel = sector_map.RadarMapPanel(None)
    _nav_panels.append(panel)
    panel.grid_combo.setCurrentIndex(2)             # 3x3 cells on the SPC boxes
    cells = len(panel._quads)
    assert cells
    key = next(iter(panel._quads))
    quad = panel._quads[key]
    index_ppd = panel._main.ppd

    panel.on_pick(key, panel._quad_labels[key])
    assert panel._zoom[0] == "__custom__"
    assert panel._zoom[2] == [round(v, 2) for v in quad]
    assert panel._main.extent == sector_map.zoom_frame(panel._zoom[2])
    assert panel._main.ppd > index_ppd
    assert "drilled in" in panel.crumb.text()
    assert "drilled in" in panel.preview_cap.text()
    # A quadrant cell is a target nowhere on the frame it defines — and gets
    # no edge of its own there either; the crumb says the loop is fetched at
    # this cell's own extent and the degree labels say where that is.
    assert panel._box_item(key) is None
    # A 3x3 of a 3x3 cell is not a view anyone asked for.
    assert not panel.grid_combo.isEnabled()

    # Back out to the level it came from, cells and all -- changing level used
    # to drop every one of them while the combo still read "3x3 grid".
    panel.go_back()
    assert panel._zoom is None and panel._scope == "us"
    assert len(panel._quads) == cells
    assert panel.grid_combo.isEnabled()

    # A whole mosaic is most of the map already: declined, and the pick falls
    # back to framing the mosaic itself, whole.
    panel.on_pick("conus", "CONUS")
    assert panel._zoom is None
    seen = panel.view.mapToScene(panel.view.viewport().rect()).boundingRect()
    assert seen.contains(panel._main.rect_for(panel._mrms_extents["conus"]))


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
    same frame; and the ocean/land boundary is its own colour, separate from the
    political lines. Neither may take cyan_hi — that is the sector boxes' hover
    and selected colour, and geography is backdrop."""
    pal = sector_map.PAL
    assert pal["m_line_wrap"] == "#000000"
    assert pal["m_coast_hi"] != pal["m_border_hi"]      # ocean/land vs political
    for token in ("m_coast_hi", "m_border_hi", "m_state_hi"):
        assert pal[token] != pal["cyan_hi"], token




def test_composite_hands_each_pixel_to_the_nearer_bird():
    """The disks are merged BY VIEW GEOMETRY, not by fetch order. Stacking them
    — first bird keeps everything it has, the rest fill the remainder — drew the
    seam on the primary's LIMB, which is the worst line on the map for it: the
    western third of North America came from GOES-East at 72 deg off nadir,
    smeared and parallax-shifted, while GOES-West sat directly over it. Offline:
    the geometry decides this, no tiles are fetched."""
    na = [-182.5, -49.0, -2.5, 77.5]               # the index view's framing
    east = sector_map._view_radius("goes-19", na, 200, 120)
    west = sector_map._view_radius("goes-18", na, 200, 120)
    assert east is not None and west is not None

    # 0 at nadir, 1 at the limb: each bird's own sub-point is its minimum, and
    # they are minima in DIFFERENT columns.
    assert east.min() < 0.05 and west.min() < 0.05
    assert east.argmin() != west.argmin()
    assert np.isinf(east).any()                    # past the limb, not a number

    # Over the eastern Pacific, GOES-West wins outright; over Florida,
    # GOES-East does. Column index for a longitude on the 200-px grid:
    col = lambda lon: int(round((lon - na[0]) / (na[1] - na[0]) * 199))
    row = lambda lat: int(round((na[3] - lat) / (na[3] - na[2]) * 119))
    assert west[row(35.0), col(-150.0)] < east[row(35.0), col(-150.0)]
    assert east[row(28.0), col(-81.0)] < west[row(28.0), col(-81.0)]

    # The crossover sits near the meridian halfway between the two sub-points
    # (75 W and 137 W), NOT on either limb.
    mid = row(40.0)
    flip = [c for c in range(199)
            if (east[mid, c] < west[mid, c]) != (east[mid, c + 1] < west[mid, c + 1])]
    assert len(flip) == 1
    lon = na[0] + flip[0] / 199.0 * (na[1] - na[0])
    assert -112.0 < lon < -100.0, lon


def test_composite_blend_feathers_the_handoff():
    """No step at the crossover, and either bird alone is taken whole where the
    other cannot see at all — a smeared limb pixel still beats bare basemap."""
    h, w = 4, 9
    base = np.zeros((h, w, 4), np.uint8)           # bird A: black, everywhere
    base[..., 3] = 255
    fill = np.zeros((h, w, 4), np.uint8)           # bird B: white, everywhere
    fill[..., :3] = 255
    fill[..., 3] = 255
    # A ramps from nadir to limb left to right; B does the opposite, so they
    # cross in the middle column.
    a = np.tile(np.linspace(0.0, 0.4, w), (h, 1))
    b = a[:, ::-1].copy()

    merged = base.copy()
    assert sector_map._blend_view_pair(merged, a, fill, b)
    row = merged[0, :, 0].astype(int)
    assert (np.diff(row) >= 0).all()               # monotonic: no step
    assert row[0] == 0 and row[-1] == 255          # each bird owns its own side
    assert 100 < row[w // 2] < 155                 # even split at the crossover
    assert (merged[..., 3] == 255).all()

    # Where the base bird is blind, the fill goes in whole, angle regardless.
    blind = base.copy()
    blind[:, :3, 3] = 0
    far = np.full((h, w), 0.97)                    # bird B, right at its limb
    assert sector_map._blend_view_pair(blind, a, fill, far)
    assert (blind[:, :3, :3] == 255).all()
    assert (blind[:, :3, 3] == 255).all()


def test_composite_crossfade_is_narrow_enough_not_to_ghost():
    """The crossfade is a DEGREE OR SO wide, not the old nine.

    Both birds are about 56 deg off nadir at the crossover, so parallax draws
    the same cloud top 15 to 25 km apart in the two disks -- and every pixel
    that is a real mix of the two is that cloud drawn twice. The wide feather
    laid that mix over a fifth of the ground both birds see -- an eight-degree
    swath down the Rockies (reported 2026-09-19). Offline: geometry only, no
    tiles."""
    na = [-125.0, -66.0, 23.0, 50.5]               # the CONUS composite's box
    w_px, h_px = 600, 300
    east = sector_map._view_radius("goes-19", na, w_px, h_px)
    west = sector_map._view_radius("goes-18", na, w_px, h_px)
    w = np.clip(0.5 + (east - west) / (2.0 * sector_map._VIEW_FEATHER), 0.0, 1.0)

    # The band at 40 N, in degrees of longitude.
    row = int(round((na[3] - 40.0) / (na[3] - na[2]) * (h_px - 1)))
    mixed = np.flatnonzero((w[row] > 0.02) & (w[row] < 0.98))
    span = (mixed[-1] - mixed[0] + 1) / (w_px - 1.0) * (na[1] - na[0])
    assert 0.5 < span < 3.0, span

    # ...and over the whole box, a few percent of the map, not a third of it.
    assert ((w > 0.02) & (w < 0.98)).mean() < 0.06


def test_a_fetch_is_judged_on_a_wider_margin_than_a_pixel():
    """Narrowing the crossfade must not quietly stop a second disk from being
    fetched. "Is this disk worth a round trip" is a different question from
    "who owns this pixel", and it keeps the old tolerance: a bird that is a
    little worse everywhere still gets asked, because the map it would fill in
    is bare without it."""
    base = np.full((8, 8), 0.50)
    near = np.full((8, 8), 0.52)                   # worse, but only just
    assert 0.02 > sector_map._VIEW_FEATHER         # ...outside the crossfade
    assert 0.02 < sector_map._VIEW_MARGIN          # ...inside the fetch margin
    assert sector_map._view_helps(base, near)
    assert not sector_map._view_helps(base, np.full((8, 8), 0.90))


def test_second_disk_is_not_fetched_when_it_cannot_help():
    """The cost guard is geometry, decided BEFORE the fetch: a bird that can
    only repeat what is on screen at a worse angle never costs a round trip."""
    ne = [-89.75, -64.0, 36.5, 51.75]              # SPC Northeast
    epac = [-180.0, -75.0, 0.0, 35.0]              # E. Pacific basin
    rad = lambda sid, box: sector_map._view_radius(sid, box, 120, 80)

    # GOES-West adds nothing over New England...
    assert not sector_map._view_helps(rad("goes-19", ne), rad("goes-18", ne))
    # ...and GOES-East is worth having over the eastern Pacific's east half.
    assert sector_map._view_helps(rad("goes-18", epac), rad("goes-19", epac))
    # No geometry to judge on (a bird with no known sub-point) -> just fetch.
    assert sector_map._view_helps(None, rad("goes-18", ne))
    assert rad("nobody-home", ne) is None


def test_a_top_is_drawn_away_from_the_birds_own_sub_point():
    """The geometry the whole correction rests on: a cloud top is imaged
    displaced away from the satellite's nadir by its height times the tangent
    of the view angle, and the two birds throw the same top OPPOSITE WAYS --
    which is the double vision. Offline: no tiles, no network."""
    lon, lat, top = -106.0, 40.0, 12.0          # the East/West crossover

    # Nothing at ground level moves. Exactly nothing -- this is what keeps
    # coastlines and city lights where they belong.
    for bird in (-75.0, -137.0):
        flat = sector_map._parallax_apparent(bird, lon, lat, 0.0)
        assert abs(float(flat[0]) - lon) < 1e-9
        assert abs(float(flat[1]) - lat) < 1e-9

    e_lon, e_lat = sector_map._parallax_apparent(-75.0, lon, lat, top)
    w_lon, w_lat = sector_map._parallax_apparent(-137.0, lon, lat, top)
    assert float(e_lon) < lon < float(w_lon)    # East throws it west, West east
    assert float(e_lat) > lat and float(w_lat) > lat        # ...both poleward

    # 12 km at 56 deg off nadir is about 18 km of ground, which at 40 N is a
    # sixth of a degree each way -- a third of a degree BETWEEN the two birds.
    assert 0.10 < lon - float(e_lon) < 0.25
    assert 0.25 < float(w_lon) - float(e_lon) < 0.45
    # The displacement grows with height and with nothing else.
    assert (lon - float(sector_map._parallax_apparent(-75.0, lon, lat, 3.0)[0])
            < lon - float(e_lon))


def test_cloud_top_height_takes_its_surface_from_the_scene():
    """The height is a temperature difference over a lapse rate, so the ZERO
    matters as much as the rate: a September afternoon runs near 300 K where
    the annual mean for 40 N is 271, and reading the surface off a climatology
    left half the parallax on the table. An overcast band, with no clear ground
    to read, falls back to the climatology rather than calling cloud tops the
    ground."""
    lat = np.linspace(47.0, 30.0, 64)[:, None]
    ok = np.ones((64, 64), bool)

    warm = np.full((64, 64), 292.0, np.float32)
    warm[20:40, 20:40] = 210.0                  # a cold shield in a warm scene
    sfc = sector_map._surface_bt(warm, ok, lat)
    assert 290.0 < float(sfc.min()) <= float(sfc.max()) < 294.0
    km = sector_map._cloud_top_km(warm, lat, sfc)
    assert 11.0 < float(km[30, 30]) < 14.0      # (292 - 210) / 6.5
    assert float(km[5, 5]) == 0.0               # the ground is the ground

    # Under the floor nothing moves: a deck a few kelvin below the surface is
    # not worth dragging the map around for.
    low = np.full((64, 64), 286.0, np.float32)
    assert float(sector_map._cloud_top_km(
        low, lat, sector_map._surface_bt(warm, ok, lat)).max()) == 0.0

    # Overcast: no warm end to find, so the climatology stands in and the tops
    # still get a height.
    over = np.full((64, 64), 230.0, np.float32)
    assert float(sector_map._cloud_top_km(
        over, lat, sector_map._surface_bt(over, ok, lat)).mean()) > 3.0


def test_deparallax_lands_the_two_disks_on_the_same_ground():
    """The point of the whole pass. Give each bird its OWN picture of one
    shield -- the same ground, drawn where that bird would draw it -- and after
    the correction the two agree, which is what leaves the crossfade nothing to
    ghost. Offline: the rasters are built here."""
    ext = [-112.0, -100.0, 36.0, 44.0]
    w, h = 240, 160                              # 20 px/deg
    top, edge = 12.0, (-108.0, -104.0)           # the shield, over the ground
    ppd = (w - 1) / (ext[1] - ext[0])

    def picture(bird):
        """What `bird` draws of that shield, and the height field that comes
        back off its own IR -- both indexed where the bird DREW it."""
        lo, hi = (float(sector_map._parallax_apparent(bird, e, 40.0, top)[0])
                  for e in edge)
        col = lambda v: int(round((v - ext[0]) * ppd))
        rgba = np.zeros((h, w, 4), np.uint8)
        rgba[..., 3] = 255
        rgba[:, col(lo):col(hi), :3] = 255
        km = np.zeros((h, w), np.float32)
        km[:, col(lo):col(hi)] = top
        return rgba, km

    east, km_e = picture(-75.0)
    west, km_w = picture(-137.0)
    center = lambda a: float(np.average(np.arange(a.shape[1]),
                                        weights=a[h // 2, :, 0] + 1e-6))
    apart = center(west) - center(east)
    assert apart > 4.0, apart                    # a third of a degree, as drawn

    assert sector_map._deparallax(east, -75.0, ext, km_e)
    assert sector_map._deparallax(west, -137.0, ext, km_w)
    # Most of the way, not all: a slab with a hard edge loses half its rim
    # each side (the cells there read as clear and never step out to find the
    # cloud -- see _parallax_offsets), which on a lone stripe is most of what
    # is left. On real scenes, where a shield is hundreds of kilometers and a
    # displacement is tens, the disks close from 9 px apart to 1 (2026-09-19).
    assert abs(center(west) - center(east)) < 0.45 * apart
    # ...and toward the ground it actually sits, not just toward each other.
    truth = (np.mean(edge) - ext[0]) * ppd
    assert abs(center(east) - truth) < abs(center(west) - truth) + 2.0
    assert abs(center(east) - truth) < 2.5 and abs(center(west) - truth) < 2.5


def test_deparallax_leaves_a_clear_scene_exactly_alone():
    """No cloud, no correction -- and no resample either, so a clear frame is
    the bytes the warp made and not a copy of them run through a spline."""
    ext = [-112.0, -100.0, 36.0, 44.0]
    rgba = np.random.default_rng(7).integers(0, 255, (60, 90, 4), dtype=np.uint8)
    before = rgba.copy()
    assert not sector_map._deparallax(rgba, -75.0, ext, np.zeros((30, 45),
                                                                np.float32))
    assert (rgba == before).all()


def test_deparallax_is_all_or_nothing_across_the_pair():
    """One corrected disk blended against an uncorrected one disagrees by MORE
    than the untouched pair did, so a bird with no window channel to read
    stands the whole pair down. Offline: an unknown bird is refused before any
    fetch is attempted."""
    ext = [-112.0, -100.0, 36.0, 44.0]
    a = np.full((40, 60, 4), 40, np.uint8)
    b = np.full((40, 60, 4), 80, np.uint8)
    keep_a, keep_b = a.copy(), b.copy()
    assert sector_map._parallax_heights("nobody-home", ext,
                                        "2026-09-19 20:01 UTC") is None
    assert not sector_map._deparallax_set([("goes-19", a), ("nobody-home", b)],
                                          ext, "2026-09-19 20:01 UTC")
    assert (a == keep_a).all() and (b == keep_b).all()


def test_the_products_hand_off_where_the_map_does():
    """ONE DECISION IN TWO PLACES. The rendered composites used to cut on a
    longitude set by hand per sector -- east of the meridian where the two
    views actually cross, with eight degrees of crossfade over it -- while the
    map cut on the geometry. Both ask the geometry now, and the feather means
    the same thing on either side, so a storm cannot sit in one place on the
    saved plate and another on the preview. Offline: no files, no network."""
    import sat

    assert sat.COMPOSITE_FEATHER == sector_map._VIEW_FEATHER

    lon = np.arange(-125.0, -66.0, 0.25)          # the CONUS composite's box
    lat = np.arange(23.0, 50.5, 0.25)
    w, e = sat._composite_view_pair(("goes_west", "goes_east"), lon, lat)
    row = int(np.argmin(np.abs(lat - 40.0)))
    # Halfway between the two sub-points, not the -100 the table used to cut on.
    cross = float(lon[int(np.argmin(np.abs(w[row] - e[row])))])
    assert -107.0 < cross < -105.0, cross
    # ...and a degree or two of crossfade over it, not eight.
    wgt = np.clip(0.5 + (w[row] - e[row]) / (2.0 * sat.COMPOSITE_FEATHER), 0, 1)
    mixed = np.flatnonzero((wgt > 0.02) & (wgt < 0.98))
    assert float(lon[mixed[-1]] - lon[mixed[0]]) < 3.0

    # The cross-agency pair lands on ITS own crossover, off the same geometry
    # and with no second table entry to keep in step.
    atl_lon = np.arange(-95.0, 20.0, 0.25)
    aw, ae = sat._composite_view_pair(("goes_east", "meteosat_0"), atl_lon, lat)
    assert -39.0 < float(atl_lon[int(np.argmin(np.abs(aw[row] - ae[row])))]) < -36.0

    # Each bird owns its own side, and where one is blind the other goes in
    # whole -- a smeared limb cell still beats a hole in the mosaic.
    plane_w, plane_e = np.zeros((4, 6)), np.ones((4, 6))
    rw = np.tile(np.linspace(0.0, 0.4, 6), (4, 1))
    re = rw[:, ::-1].copy()
    got = sat._composite_blend_pair(plane_w, plane_e, rw, re)
    assert (np.diff(got[0]) >= 0).all()
    assert got[0, 0] == 0.0 and got[0, -1] == 1.0
    blind = np.full((4, 6), np.nan)
    assert (sat._composite_blend_pair(blind, plane_e, rw, re) == 1.0).all()
    assert (sat._composite_blend_pair(plane_w, blind, rw, re) == 0.0).all()


def test_composite_frames_are_paired_on_the_clock():
    """The birds run on their own slot clocks, and the blend band is ground BOTH
    of them see well — which is exactly where two frames ten minutes apart would
    draw the same storm twice."""
    assert sector_map._slot_of("2026-08-06 22:20 UTC") == "20260806222000"
    assert sector_map._slot_of("not a timestamp") is None

    frames = [(None, "2026-08-06 21:50 UTC"), (None, "2026-08-06 22:00 UTC"),
              (None, "2026-08-06 22:10 UTC")]
    assert sector_map._nearest_frame(frames, "2026-08-06 21:58 UTC")[1] \
        == "2026-08-06 22:00 UTC"
    # Across an hour boundary: five minutes is five minutes, however the slot
    # digits read (215500 vs 220000 is 4500 apart as an integer).
    hour = [(None, "2026-08-06 21:55 UTC"), (None, "2026-08-06 22:10 UTC")]
    assert sector_map._nearest_frame(hour, "2026-08-06 22:00 UTC")[1] \
        == "2026-08-06 21:55 UTC"
    # Unparseable stamps fall back to the newest rather than raising.
    assert sector_map._nearest_frame(frames, "???")[1] == "2026-08-06 22:10 UTC"
    assert sector_map._nearest_frame([], "2026-08-06 22:10 UTC") is None


def test_composite_declines_a_raster_it_cannot_line_up():
    """The services size their own output — fetch_slider_map clamps past ~2.4
    Mpx — so the two disks can come back on different grids. Half a map painted
    at the wrong scale is worse than one bird's honest coverage."""
    base = np.zeros((4, 9, 4), np.uint8)
    base[..., 3] = 255
    other = np.full((3, 7, 4), 255, np.uint8)
    rad = np.zeros((4, 9))
    assert not sector_map._blend_view_pair(base, rad, other, np.zeros((3, 7)))
    assert (base[..., :3] == 0).all()               # untouched

    # Right rasters, geometry sized to something else -> the plain gap fill,
    # which needs no geometry at all.
    fill = np.full((4, 9, 4), 255, np.uint8)
    base[:, :2, 3] = 0
    assert sector_map._blend_view_pair(base, np.zeros((2, 2)), fill, rad)
    assert (base[:, :2, :3] == 255).all()           # the gap took the fill
    assert (base[:, 2:, :3] == 0).all()             # the rest kept the base


def test_databar_line_matches_the_products_bar():
    """The panel's strip and the rendered product's strip say the SAME thing.
    sector_map keeps its own copy of the wording rule so the GUI doesn't import
    matplotlib to open a window; this is what stops the copy drifting."""
    import fb_databar
    for ident, valid in (
            ("GOES-East · Clean IR Window (10.3 µm)", "2026-08-06 22:30 UTC"),
            ("Composite: GOES East+West · GeoColor", ""),
            ("", "2026-08-06 22:30 UTC"),
            ("", "")):
        assert sector_map._databar_line(ident, valid) \
            == fb_databar.bar_text(ident, valid), (ident, valid)


def test_databar_line_matches_the_products_bar_with_a_resolution():
    """The two copies of the wording rule must stay in sync on the resolution
    field too, not just identity and valid time -- it joins the IDENTITY half,
    which is where COD sets theirs."""
    import fb_databar
    for ident, valid, res in (
            ("GOES-East · Clean IR Window (10.3 µm)", "2026-08-06 22:30 UTC", "2.0 km"),
            ("Composite: GOES East+West · GeoColor", "", "4.5 km"),
            ("", "2026-08-06 22:30 UTC", "2.0 km"),
            ("GOES-East", "2026-08-06 22:30 UTC", None),
            ("", "", "")):
        assert sector_map._databar_line(ident, valid, res) \
            == fb_databar.bar_text(ident, valid, res), (ident, valid, res)


def test_databar_resolution_joins_the_identity_not_the_time():
    """'2.0 KM' sits with WHAT the picture is, between the identity and the
    pipe, not with WHEN it is good for -- two frames of the same channel at the
    same minute can be different pictures if one landed on a coarser grid,
    which is exactly what varies on a composite."""
    import fb_databar
    line = fb_databar.bar_text("GOES-East Clean IR", "2026-08-06 22:30 UTC", "2.0 km")
    assert line == "GOES-EAST CLEAN IR  \u00b7  2.0 KM  |  2026-08-06 22:30 UTC"
    # Resolution alone (no identity) still reads, and stays out of the time half.
    assert fb_databar.bar_text("", "2026-08-06 22:30 UTC", "2.0 km") \
        == "2.0 KM  |  2026-08-06 22:30 UTC"
    # No resolution at all -> the line is exactly what it always was.
    assert fb_databar.bar_text("GOES-East Clean IR", "2026-08-06 22:30 UTC") \
        == "GOES-EAST CLEAN IR  |  2026-08-06 22:30 UTC"


def test_grid_res_km_reads_what_was_actually_drawn():
    """The number comes off the image that was blitted -- span and column
    count -- not an instrument spec sheet. A regional crop that strided the
    fixed 2 km grid down to 4 km must say 4, not repeat ABI's nadir number."""
    import sat
    # 2000 km across, 1000 columns -> 2 km/px, the ABI nadir figure.
    assert sat.grid_res_km(2_000_000, 1000) == 2.0
    # The same span at half the columns (a strided crop) reads coarser.
    assert sat.grid_res_km(2_000_000, 500) == 4.0
    # Degrees of longitude convert through KM_PER_DEG.
    got = sat.grid_res_km(10.0, 100, degrees=True)
    assert abs(got - 11.132) < 0.01
    # Degenerate input answers None rather than raising or dividing by zero.
    assert sat.grid_res_km(0, 100) is None
    assert sat.grid_res_km(100, 1) is None
    assert sat.grid_res_km(100, 0) is None


def test_res_note_formats_for_the_strip():
    import sat
    assert sat.res_note(2.0) == "2.0 km"
    assert sat.res_note(0.5) == "0.5 km"
    assert sat.res_note(11.132) == "11 km"          # >= 10 km drops the decimal
    assert sat.res_note(None) is None
    assert sat.res_note(0) is None
    assert sat.res_note(-3) is None
    assert sat.res_note(float("nan")) is None


def test_composite_resolution_follows_the_span_not_a_hand_set_table():
    """A drilled-in box gets a finer grid than the basin it came out of, with no
    per-sector table entry -- the grid follows the extent actually being
    rendered. Never finer than the source: ABI's own 2 km (0.5 km on the
    visible channel) is the floor no span can push past."""
    import sat
    wide = sat.composite_res_for([-170, -52, 7, 75], 14)      # North America
    narrow = sat.composite_res_for([-84.5, -80.0, 26.0, 30.0], 14)  # a drilled-in box
    assert narrow < wide
    # The floor holds regardless of how small the box gets.
    tiny = sat.composite_res_for([-80.1, -80.0, 26.0, 26.1], 14)
    assert tiny >= sat.composite_native_deg(14) - 1e-9
    # The visible channel's floor is finer (0.5 km native vs 2 km).
    assert sat.composite_native_deg(2) < sat.composite_native_deg(14)


def test_composite_skip_never_throws_away_more_than_the_grid_can_use():
    """The stride keeps the source at or below the grid's own spacing -- nothing
    is discarded that the blend would have kept, and a coarse continental view
    still gets to skip most of the disk."""
    import sat
    native = sat.composite_native_deg(14)
    assert sat.composite_skip_for(native, 14) == 1        # as fine as the source
    assert sat.composite_skip_for(native * 4, 14) == 4     # 4x coarser -> stride 4
    assert sat.composite_skip_for(0.0, 14) >= 1            # never zero or negative


def test_panel_resolution_note_matches_the_products():
    """sector_map's own res note reads the same units the same way."""
    import sector_map
    assert sector_map._res_note([-125, -66], 1967) is not None
    assert sector_map._res_note([-125, -66], 0) is None
    assert sector_map._res_note(None, 1967) is None


def test_databar_keeps_microns_out_of_millimetres():
    """str.upper() maps the micro sign to a Greek capital Mu, which sets as a
    plain M — so a caps pass turns '10.3µm' into '10.3 MM' and relabels
    micrometres as millimetres on the face of the product. Every IR and WV
    channel on the menu carries one."""
    import fb_databar
    for fn in (sector_map._databar_line, fb_databar.bar_text):
        line = fn("Clean IR Window (10.3 µm)", "2026-08-06 22:30 UTC")
        assert "µm" in line, line
        assert "MM" not in line, line
        assert "CLEAN IR WINDOW" in line            # the rest still capitalises
        assert "  |  " in line                      # COD's separator


def test_databar_is_one_centred_line_on_the_panel():
    """COD's strip is ONE centred line, not a left/right split: a centred line
    has nowhere to overflow to, so a long one just sets smaller instead of the
    identity and the stamp colliding in the middle."""
    from PyQt6.QtWidgets import QGraphicsScene

    class _Owner:                       # MapPanel pins itself to its owner
        _live_map_panels = []

    scene = QGraphicsScene()
    # 960 x 720 — a real embedded-panel size, wide enough that a normal line
    # fits at full size and only a silly one has to be cut down.
    panel = sector_map.MapPanel(scene, _Owner(), [-100, -60, 20, 50], {}, 24.0)

    panel.set_databar("GOES-East · Clean IR Window (10.3 µm)",
                      "2026-08-06 22:30 UTC")
    assert panel._bar_items is not None
    rect, rule, text = panel._bar_items
    # The band spans the panel's full width and sits on its foot.
    assert abs(rect.rect().width() - panel.width) < 0.5
    assert abs(rect.rect().bottom() - (panel.y0 + panel.height)) < 0.5
    assert rule.rect().top() == rect.rect().top()          # a lid, not a box

    # Centred, and inside the bar's own padding.
    br = text.boundingRect()
    centre = text.pos().x() + br.width() / 2.0
    assert abs(centre - (panel.x0 + panel.width / 2.0)) < 1.0
    assert br.width() <= panel.width - 2 * panel._BAR_PAD

    # A very long line sets smaller, then elides — but never runs off the ends,
    # and never past the floor where it would stop being readable at all.
    before = text.font().pointSizeF()
    panel.set_databar("Composite: GOES East+West · " + "X" * 200,
                      "2026-08-06 22:30 UTC")
    assert text.font().pointSizeF() < before
    assert text.font().pointSizeF() >= panel._BAR_PT_MIN
    assert text.boundingRect().width() <= panel.width - 2 * panel._BAR_PAD

    # Eliding is applied to what is DRAWN, never folded back into the source —
    # re-laying the panel out must not eat the string a word at a time.
    long_line = panel._bar_line
    for _ in range(5):
        panel._place_databar()
    assert panel._bar_line == long_line

    # Nothing to say -> no strip at all, not an empty black band.
    panel.set_databar("", "")
    assert panel._bar_items is None


def test_the_strip_rides_the_frame_through_the_player():
    """What the panel shows and what its strip says step together. The fetch
    hands each frame its own (identity, valid) alongside the QImage, so
    scrubbing the loop rewrites the line instead of leaving the first frame's
    time under the twelfth frame's weather.

    Frames that carry no strip — a cached still, the radar insets — leave the
    foot of the map alone rather than getting a line parsed out of a caption.
    """
    panel = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(panel)
    panel.show_sector("composite_conus", "CONUS")
    geo = panel._geo_panel
    img = QImage(600, 300, QImage.Format.Format_RGBA8888)
    img.fill(QColor(10, 200, 250))

    panel._anim_frames = [
        ([(geo, img)], "cap one", ("GOES-East · Clean IR Window (10.3 µm)",
                                   "2026-08-06 22:30 UTC")),
        ([(geo, img)], "cap two", ("GOES-East · Clean IR Window (10.3 µm)",
                                   "2026-08-06 22:40 UTC")),
    ]
    panel._show_anim_frame(0)
    assert geo._bar_items is not None
    assert "22:30 UTC" in geo._bar_items[2].text()

    panel._show_anim_frame(1)                       # the strip follows the step
    assert "22:40 UTC" in geo._bar_items[2].text()

    # A 2-tuple frame is the insets' shape: no strip asked for, none invented.
    bare = sector_map.SatSectorMapPanel(None, _NAV_SATS, "Test bird")
    _nav_panels.append(bare)
    bare.show_sector("composite_conus", "CONUS")
    bare._anim_frames = [([(bare._geo_panel, img)], "cap")]
    bare._show_anim_frame(0)
    assert bare._geo_panel._bar_items is None


def test_databar_sits_inside_the_map_not_under_the_plate():
    """The strip goes ON the imagery, at the foot of the map axes — not below
    the finished product. The picture is the part that travels: cropped out of
    the plate and pasted somewhere, it has to take the caption with it."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.25, 0.9, 0.65])     # a map with a colorbar band
    h = fb_databar.draw_on_axes(ax, "GOES-East CONUS - Ch 14", "2026-08-06 22:30 UTC")
    assert 0.0 < h < 0.5

    # Both rectangles are on the AXES, in axes fractions.
    assert len(ax.patches) == 2                     # the band and its cyan lid
    band, rule = sorted(ax.patches, key=lambda r: r.get_height(), reverse=True)
    # Flush with the axes' own bottom edge, spanning its full width...
    assert band.get_xy() == (0.0, 0.0)
    assert band.get_width() == 1.0
    assert abs(band.get_height() - h) < 1e-9
    # ...the lid on top of it, not a box around it.
    assert rule.get_height() < band.get_height()
    assert abs((rule.get_xy()[1] + rule.get_height()) - h) < 1e-9

    # One centred line, and NOTHING at figure level — a figure-level band is
    # exactly what a caption under the colorbar would have been.
    assert len(ax.texts) == 1
    assert ax.texts[0].get_ha() == "center"
    assert abs(ax.texts[0].get_position()[0] - 0.5) < 1e-9
    assert not fig.patches and not fig.texts
    plt.close(fig)


def test_databar_takes_its_band_out_of_the_view_not_the_picture():
    """The strip is opaque, so on a full disk it was cutting the southern limb
    off mid-arc. It makes its own room instead: the map's bottom edge goes down
    by the strip's height, and the band that opens up is outside the boundary
    cartopy clips the imagery to — empty canvas, not picture."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import fb_databar

    fig = plt.figure(figsize=(15, 10))          # the sat family's canvas
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.Geostationary(
        central_longitude=140.7, satellite_height=35785863.0))
    fig.canvas.draw()
    box_before = ax.get_position()
    lo_before, hi_before = ax.get_ylim()

    h = fb_databar.draw_on_axes(ax, "Himawari-9 - IR 11.2 µm", "2026-08-11 00:10 UTC")
    fig.canvas.draw()
    box_after = ax.get_position()
    lo_after, hi_after = ax.get_ylim()

    assert 0.0 < h < 0.5
    # The view grew DOWNWARD by exactly the strip's band: what used to be the
    # bottom of the picture now sits on the bar's top edge, so the whole disk
    # is above the strip instead of behind it.
    assert hi_after == hi_before
    assert abs((lo_before - lo_after) / (hi_after - lo_after) - h) < 1e-3
    # Paid for out of the settled box's WIDTH -- its height, which every
    # colorbar and save bbox in the family is measured against, is untouched.
    assert abs(box_after.height - box_before.height) < 1e-9
    assert box_after.width < box_before.width

    # Once per axes: an animation reusing its figure must not walk the bottom
    # edge down a band per frame.
    fb_databar.draw_on_axes(ax, "Himawari-9 - IR 11.2 µm", "2026-08-11 00:20 UTC")
    assert ax.get_ylim() == (lo_after, hi_after)
    plt.close(fig)


def test_databar_leaves_a_plain_axes_alone():
    """On a map the extra band is margin outside the boundary; on an ordinary
    axes it would just be a longer AXIS -- the meso cross-sections' pressure
    scale hung below the surface to make room for a caption. Those keep the
    strip over the plot."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.25, 0.9, 0.65])
    ax.set_ylim(1000, 150)                      # a cross-section's pressure axis
    h = fb_databar.draw_on_axes(ax, "HAFS-A W-E cross section", "F012")
    assert 0.0 < h < 0.5
    assert ax.get_ylim() == (1000, 150)
    plt.close(fig)


def test_databar_lifts_a_legend_it_would_cover():
    """The radar frames anchor their hazard key at the map's LOWER LEFT, which
    is the band the bar takes — and because the line is centred, a tall key eats
    the start of it. The bar makes room for itself."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.1, 0.9, 0.8])
    ax.plot([0, 1], [0, 1], label="Tornado Warning")
    ax.plot([0, 1], [1, 0], label="Flood Warning")
    leg = ax.legend(loc="lower left", fontsize=8)

    fig.canvas.draw()
    before = leg.get_window_extent(fig.canvas.get_renderer()).transformed(
        ax.transAxes.inverted()).y0
    h = fb_databar.draw_on_axes(ax, "MRMS Base Reflectivity", "2026-08-06 22:30 UTC")
    fig.canvas.draw()
    after = leg.get_window_extent(fig.canvas.get_renderer()).transformed(
        ax.transAxes.inverted()).y0

    assert before < h                                # it was in the way
    assert after >= h - 1e-6                         # and now it is clear
    plt.close(fig)


def test_databar_fits_at_the_dpi_the_file_is_written_at():
    """The fit has to hold in the FILE, not on the canvas.

    Glyph advances are hinted to whole pixels at the resolution being drawn, so
    a line measured on the 100-dpi canvas renders a different width when
    savefig writes it at 200 — 8% wider on the North America composite's
    182-character line, which ran a fitted strip off both ends of the picture
    and cut the G off GOES. It does not even move one way: that line measured
    0.728 of the figure at 100 dpi, 0.809 at 150, 0.789 at 200.

    So the strip is pinned at every dpi the family saves at: 200 for the
    satellite plates and plain pictures, 140 for radar and meso."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    long_line = ("GOES East + West Composite (North America) - Ch 14 Brightness "
                 "Temperature", "WEST 2026-09-03 12:25:06 UTC  |  EAST "
                 "2026-09-03 12:25:06 UTC  |  GLM Flashes (300s window, 5s age bins)")
    fig = plt.figure(figsize=(15, 10))
    ax = fig.add_axes([0.125, 0.10, 0.775, 0.80])
    fig.canvas.draw()
    fb_databar.draw_on_axes(ax, *long_line)

    bar = [t for t in ax.texts if "COMPOSITE" in t.get_text()]
    assert len(bar) == 1
    t = bar[0]
    avail = ax.get_position().width
    for dpi in (140, 200, 100):
        frac = fb_databar._text_frac(fig, t, dpi)
        assert frac <= avail, (dpi, round(frac, 4), round(avail, 4))
    plt.close(fig)


def test_databar_lifts_the_corner_stamps_as_one_stack():
    """Corner stamps land in the band the bar takes — meso_wpac's headline
    number sits 1.4% up the axes — and they come in stacks: sat.py writes three
    GLM strike-time rows 3% apart, where the order IS the reading (earliest at
    the top, latest at the foot). So the whole corner goes up by one band, not
    just the rows that were covered; lifting only those would shuffle the middle
    row above the first and leave three unrelated timestamps."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.2, 0.9, 0.7])
    ax.set_xlim(0, 1); ax.set_ylim(0, 1)
    ys = [0.072, 0.042, 0.012]              # earliest, mid, latest — top to foot
    rows = [ax.text(0.012, y, f"20260806: 22:3{i}:00:000", transform=ax.transAxes)
            for i, y in enumerate(ys)]
    # A label in DATA coordinates is pinned to the ground and must not move.
    pinned = ax.text(0.5, 0.02, "Havana")

    h = fb_databar.draw_on_axes(ax, "GOES-East CONUS - Ch 14", "2026-08-06 22:30 UTC")
    after = [t.get_position()[1] for t in rows]

    assert all(y >= h - 1e-9 for y in after)            # the stack cleared the band
    assert all(abs((a - b) - h) < 1e-9                  # ...by ONE band, all of it
               for a, b in zip(after, ys))
    assert after == sorted(after, reverse=True)         # and kept its order
    assert pinned.get_position() == (0.5, 0.02)         # the ground label stayed put
    # The bar's own line is not one of the stamps: it stays centred on the strip.
    bar = [t for t in ax.texts if "GOES-EAST" in t.get_text()]
    assert len(bar) == 1 and abs(bar[0].get_position()[1] - h / 2.0) < 1e-9
    plt.close(fig)


def test_databar_leaves_a_clear_corner_alone():
    """Nothing under the strip, nothing moves — the lift is for stamps the bar
    would bury, not a standing offset applied to every corner."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.2, 0.9, 0.7])
    ax.set_xlim(0, 1); ax.set_ylim(0, 1)
    t = ax.text(0.012, 0.30, "well clear", transform=ax.transAxes)
    fb_databar.draw_on_axes(ax, "GOES-East CONUS - Ch 14", "2026-08-06 22:30 UTC")
    assert t.get_position() == (0.012, 0.30)
    plt.close(fig)


def test_the_plain_image_lands_beside_the_plate():
    """The print-out is named off the product it came from, so the two sit
    together in the product folder and it is obvious which plate a plain
    picture belongs to."""
    import sat
    assert sat.bare_image_path("/out/sat/20260903/conus_14.png") \
        == "/out/sat/20260903/conus_14_plain.png"
    assert sat.bare_image_path("frame.jpg") == "frame_plain.jpg"
    assert sat.bare_image_path("noext") == "noext_plain.png"
    assert sat.bare_image_path("") is None
    assert sat.bare_image_path(None) is None


def test_the_plain_image_is_off_for_animation_frames(monkeypatch):
    """A frame is not a print-out. The frames render into the directory the
    encoder then reads, and a second PNG beside each one would either land in
    the loop or read as a frame that failed to number itself — so sat_animate
    and the pool worker switch the plain save off around each frame, the way
    they already do the progress chatter.

    FB_BARE_IMAGE=0 is the standing opt-out, for a run that wants the plate
    and nothing else."""
    import sat
    assert sat.bare_image_enabled()

    monkeypatch.setattr(sat, "_BARE_IMAGE_ENABLED", False)
    assert not sat.bare_image_enabled()          # a frame render, mid-loop
    monkeypatch.setattr(sat, "_BARE_IMAGE_ENABLED", True)

    for off in ("0", "false", "no", "off", "OFF"):
        monkeypatch.setenv("FB_BARE_IMAGE", off)
        assert not sat.bare_image_enabled(), off
    monkeypatch.setenv("FB_BARE_IMAGE", "1")
    assert sat.bare_image_enabled()


def test_the_plain_image_is_the_map_and_everything_drawn_on_it():
    """What the crop takes: the map axes — the picture, the strip, the
    graticule and the slim scale that were just drawn on it. The banner sits
    above that box and the plate's own colorbar below, so neither rides
    along."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import numpy as np
    import sat, os, tempfile

    fig = plt.figure(figsize=(18, 11))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66, 23, 50])
    mesh = ax.pcolormesh(np.linspace(-125, -66, 12), np.linspace(23, 50, 8),
                         np.random.rand(7, 11), transform=ccrs.PlateCarree())
    ax.gridlines(draw_labels=True)          # the plate's, labels outside
    # The plate's furniture: a colorbar below the map, which is what the plain
    # picture copies its scale from.
    cax = fig.add_axes([0.2, 0.03, 0.6, 0.02])
    cb = fig.colorbar(mesh, cax=cax, orientation="horizontal")
    cb.set_label("Temp (°C)")
    fig.canvas.draw()

    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "conus_14_plain.png")
        got = sat.save_bare_image(ax, "GOES-East CONUS · Ch 14",
                                  "2026-09-03 08:11 UTC", out)
        assert got == out and os.path.exists(out)

        # The strip is on the map, and the labels are ours: axes-fraction text
        # on the picture, not cartopy's margin labels outside the crop.
        assert any(t.get_text().startswith("GOES-EAST CONUS") for t in ax.texts)
        edge = [t.get_text() for t in ax.texts
                if "°" in t.get_text() and t.get_transform() is ax.transAxes]
        assert edge, "no graticule labels on the picture"
        assert any(t.endswith("N") for t in edge) and any(t.endswith("W")
                                                          for t in edge)
        # The lines are still there — an unlabelled gridliner of our own.
        assert [c for c in ax.get_children()
                if type(c).__name__ == "Gridliner"]

        # The scale is INSIDE the map — an inset, so it lives on the axes as a
        # child rather than in fig.axes.
        scales = [a for a in ax.child_axes if a is not ax]
        assert scales, "no slim scale on the plain picture"
        inset = scales[-1]
        p_ax, p_in = ax.get_position(), inset.get_position()
        assert p_ax.x0 <= p_in.x0 and p_in.x1 <= p_ax.x1
        assert p_ax.y0 <= p_in.y0 and p_in.y1 <= p_ax.y1
        assert p_in.width / p_ax.width < 0.03      # thin: ~1% of the picture

        # The crop is the map's box: as wide as the axes, not as the figure.
        from PIL import Image
        w, h = Image.open(out).size
        fw, fh = fig.get_size_inches()
        assert abs(w - p_ax.width * fw * 200) < 3, (w, p_ax.width * fw * 200)
        assert abs(h - p_ax.height * fh * 200) < 3
    plt.close(fig)


def test_the_plain_scale_is_the_plate_s_own():
    """It is copied off the colorbar the product already drew, not passed in:
    the engines keep those numbers in branch-local variables that a product
    taking another path never binds. RGB recipes build no colorbar (their key
    is swatches), so they get no scale and need no test for it. Where a product
    built two — the Sandwich, a grayscale visible bar with an IR bar over it —
    the IR one is the one a reader is putting a number to."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
    import sat

    fig, ax = plt.subplots()
    assert sat._plate_colorbar(fig) is None         # nothing drawn one yet

    first = fig.colorbar(ax.pcolormesh(np.random.rand(4, 4)),
                         cax=fig.add_axes([0.2, 0.10, 0.6, 0.02]),
                         orientation="horizontal")
    last = fig.colorbar(ax.pcolormesh(np.random.rand(4, 4)),
                        cax=fig.add_axes([0.2, 0.03, 0.6, 0.02]),
                        orientation="horizontal")
    assert sat._plate_colorbar(fig) is last is not first
    plt.close(fig)


def test_the_style_decides_which_picture_is_the_product(monkeypatch):
    """TV writes the plate and keeps the plain picture beside it; Simple writes
    the plain picture AS the product and no plate at all. Either way the
    archive is a copy of whatever was written, not a second render."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import sat, os, tempfile

    def _fig():
        f = plt.figure(figsize=(12, 8))
        a = f.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
        a.set_extent([-125, -66, 23, 50])
        f.canvas.draw()
        return f, a

    with tempfile.TemporaryDirectory() as d:
        # --- TV: plate at the path, plain picture beside it
        fig, ax = _fig()
        out = os.path.join(d, "tv.png")
        arch = os.path.join(d, "tv_archive.png")
        assert sat.save_product(fig, ax, "GOES-East CONUS", "08:11 UTC",
                                out, archive=arch) == out
        assert os.path.exists(out) and os.path.exists(arch)
        assert os.path.exists(sat.bare_image_path(out))
        assert os.path.getsize(out) == os.path.getsize(arch)   # a copy
        plt.close(fig)

        # --- Simple: the plain picture IS the product, and stands alone
        monkeypatch.setattr(sat, "_PRODUCT_STYLE", "simple")
        fig, ax = _fig()
        out2 = os.path.join(d, "simple.png")
        assert sat.save_product(fig, ax, "GOES-East CONUS", "08:11 UTC",
                                out2) == out2
        assert os.path.exists(out2)
        assert not os.path.exists(sat.bare_image_path(out2)), \
            "simple style wrote a sibling as well as the product"
        plt.close(fig)


def test_simple_style_survives_the_switches_that_suppress_the_extra_file(monkeypatch):
    """The animation suppression and FB_BARE_IMAGE exist to stop an EXTRA file
    appearing beside the plate. Neither may cancel the plain picture when it is
    the product itself — a Generate that returns no file is a failed job, and
    an animation in Simple style is a plain loop by definition."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import sat, os, tempfile

    monkeypatch.setattr(sat, "_PRODUCT_STYLE", "simple")
    monkeypatch.setattr(sat, "_BARE_IMAGE_ENABLED", False)      # mid-animation
    monkeypatch.setenv("FB_BARE_IMAGE", "0")
    assert not sat.bare_image_enabled()

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66, 23, 50])
    fig.canvas.draw()
    with tempfile.TemporaryDirectory() as d:
        out = os.path.join(d, "frame_000.png")
        assert sat.save_product(fig, ax, "GOES-East CONUS", "08:11 UTC",
                                out) == out
        assert os.path.exists(out)
    plt.close(fig)


def test_the_rgb_key_rides_the_plain_picture():
    """An RGB composite has no colour scale — what a colour means is a scene
    type — so the plate answers it with a swatch key hung under the map, and
    the plain crop was leaving with nothing. The chips come along, laid over
    the imagery just above the data bar, from the same recipe the plate drew
    (left on the figure by _draw_rgb_scale)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import sat

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66, 23, 50])
    fig.canvas.draw()

    # Nothing stashed -> nothing drawn, and no complaint: that is every
    # single-channel product.
    assert sat._bare_rgb_key(ax, floor=0.05) == 0.0
    assert not ax.patches

    fig._fb_rgb_key = ({"legend": sat._LEGEND_NTM}, None)
    took = sat._bare_rgb_key(ax, floor=0.05)
    assert took > 0.0
    labels = [t.get_text() for t in ax.texts]
    assert "fog / low stratus" in labels
    assert any(t.startswith("convection") for t in labels)   # the ramp chip
    # Every chip sits ABOVE the bar's band and inside the picture.
    for pch in ax.patches:
        box = pch.get_bbox()
        assert box.y0 >= 0.05 - 1e-9 and box.y1 <= 1.0
    plt.close(fig)


def test_the_plain_image_never_loses_the_product():
    """A second picture is a bonus; the product is not. Anything that goes
    wrong in here is logged and swallowed — the plate is already on disk by the
    time this runs."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import sat

    fig = plt.figure(figsize=(6, 4))
    ax = fig.add_subplot(1, 1, 1)
    # An unwritable path: savefig raises inside, and the caller sees None.
    assert sat.save_bare_image(ax, "X", "Y", "/proc/nope/deeper/x.png") is None
    plt.close(fig)


def test_databar_switches_off():
    """FB_DATABAR=0 draws nothing at all, rather than an empty black band."""
    import os
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_databar

    fig = plt.figure(figsize=(8, 6))
    ax = fig.add_axes([0.1, 0.1, 0.8, 0.8])
    old = os.environ.get("FB_DATABAR")
    os.environ["FB_DATABAR"] = "0"
    try:
        assert fb_databar.draw_on_axes(ax, "GOES-East", "2026-08-06 22:30 UTC") == 0.0
        assert not ax.patches and not ax.texts
    finally:
        if old is None:
            del os.environ["FB_DATABAR"]
        else:
            os.environ["FB_DATABAR"] = old
    # Nothing to say is also nothing to draw.
    assert fb_databar.draw_on_axes(ax, "", "") == 0.0
    assert not ax.patches and not ax.texts
    plt.close(fig)


def test_seviri_slot_time_steps_one_repeat_cycle_per_frame():
    """Every frame of a loop gets its OWN SEVIRI slot, aged past EUMETSAT's
    near-real-time license gate.

    Regression: the composite pane used to ask for a raw `now - 15min*offset`.
    The newest few frames landed inside the ~65 min gate, EUMETSAT 403'd them,
    and fetch_seviri's fallback -- which ignored the requested time entirely --
    dropped all of them onto one shared scene. The end of a 48-frame Atlantic
    loop rendered bit-identical on both panes (the GOES side is time-matched to
    whatever slot Meteosat lands on), so the loop simply stopped moving while
    the caption's clock kept counting."""
    import sat

    anchor = dt.datetime(2026, 8, 11, 4, 46, 17, tzinfo=dt.timezone.utc)
    slots = [sat._seviri_slot_time(k, anchor) for k in range(48)]

    assert len(set(slots)) == len(slots)
    assert all(a - b == dt.timedelta(minutes=sat.SEVIRI_SLOT_MIN)
               for a, b in zip(slots, slots[1:]))
    # Snapped to the :00/:15/:30/:45 repeat-cycle grid...
    assert all(s.minute % sat.SEVIRI_SLOT_MIN == 0 and s.second == 0 for s in slots)
    # ...and even the newest frame clears the license gate.
    assert (anchor - slots[0]) >= dt.timedelta(minutes=sat._SEVIRI_NRT_LAG_MIN)


def test_seviri_slot_time_ignores_the_wall_clock_when_anchored():
    """A long render must not walk the loop forward underneath itself.

    Frames used to each call dt.now() when resolving their own slot, so a render
    outlasting one 15-min repeat cycle -- routine at 48 frames -- left neighbours
    colliding on a slot or skipping one, and drifted them off the slots the
    pre-fetch had warmed (pushing workers into live Data Tailor jobs that hit the
    3-customisation ceiling). sat_animate now resolves one origin per run."""
    import sat

    anchor = dt.datetime(2026, 8, 11, 4, 46, 17, tzinfo=dt.timezone.utc)

    class _NoClock:
        @staticmethod
        def now(*a, **k):
            raise AssertionError("dt.now() consulted despite an explicit anchor")

    real = sat.dt
    sat.dt = _NoClock
    try:
        anchored = [sat._seviri_slot_time(k, anchor) for k in (0, 7, 47)]
        # The pre-fetch plan must land on exactly the slots the frames ask for.
        plan = sat._seviri_prefetch_plan("composite_atlantic", 14, 48, anchor=anchor)
        assert [p["date"] for p in plan] == [sat._seviri_slot_time(k, anchor)
                                             for k in range(48)]
    finally:
        sat.dt = real

    # An anchor 20 min later is a DIFFERENT origin; within one run it is shared.
    assert anchored[0] != sat._seviri_slot_time(0, anchor + dt.timedelta(minutes=20))
    assert sat._seviri_prefetch_plan("conus", 14, 12, anchor=anchor) == []
    assert all(p["is_iodc"] for p in
               sat._seviri_prefetch_plan("east_africa_iodc", 14, 4, anchor=anchor))


def _two_bird_pair(gain, h=200, w=300):
    """A scene both birds see, rendered darker by one of them by `gain`."""
    rng = np.random.default_rng(7)
    scene = rng.integers(40, 210, size=(h, w), dtype=np.int16)
    def rgba(g):
        a = np.zeros((h, w, 4), np.uint8)
        a[..., :3] = np.clip(scene * g, 0, 255).astype(np.uint8)[..., None]
        a[..., 3] = 255
        return a
    return rgba(1.0), rgba(gain)


def test_second_bird_is_levelled_to_the_first():
    """The composite birds' two halves must not read as a bright half and a dark
    half joined down the middle.

    Their map imagery comes from two different services -- CIRA's GeoColor for
    the GOES disk, EUMETView's GeoColour for Meteosat-0 -- which render the same
    cloud at materially different brightness. Geometry decides which bird owns a
    pixel; exposure has to be reconciled first or the join is a visible step."""
    base, fill = _two_bird_pair(0.75)          # fill renders ~25% darker
    both = np.ones(base.shape[:2], bool)

    before = abs(float(np.median(fill[..., :3])) - float(np.median(base[..., :3])))
    levelled = sector_map._level_to(base, fill, both)
    after = abs(float(np.median(levelled[..., :3])) - float(np.median(base[..., :3])))
    assert after < before / 4, f"still {after:.1f} counts apart (was {before:.1f})"
    assert levelled is not fill, "must not mutate the caller's raster in place"
    assert (fill[..., 3] == levelled[..., 3]).all(), "alpha must survive levelling"


def test_levelling_declines_rather_than_guessing():
    """It corrects exposure; it does not invent one."""
    base, fill = _two_bird_pair(0.75)
    full = np.ones(base.shape[:2], bool)

    # Too little shared ground to measure a ratio on.
    tiny = np.zeros(base.shape[:2], bool)
    tiny[:2, :2] = True
    assert sector_map._level_to(base, fill, tiny) is fill
    assert sector_map._level_to(base, fill, None) is fill

    # Deep night on both sides: a ratio between two near-blacks is noise.
    night_b, night_f = (b // 40 for b in _two_bird_pair(0.75))
    assert sector_map._level_to(night_b, night_f, full) is night_f

    # Already matched -- leave the bytes alone.
    assert sector_map._level_to(base, base.copy(), full).tolist() == base.tolist()

    # A flat raster has no ramp to fit against.
    flat = np.zeros_like(fill)
    flat[..., :3] = 90
    flat[..., 3] = 255
    assert sector_map._level_to(base, flat, full) is flat

    # A wildly different scene is clamped, never allowed to blow out the map.
    _, very_dark = _two_bird_pair(0.05)
    out = sector_map._level_to(base, very_dark, full)
    _lo, hi = sector_map._LEVEL_SPREAD_LIMITS

    def _spread(a):
        lum = a[..., :3].astype(float).mean(axis=2).ravel()
        return float(np.percentile(lum, 90) - np.percentile(lum, 10))

    grew = _spread(out) / max(_spread(very_dark), 1e-6)
    assert grew <= hi + 0.05, f"contrast grew {grew:.2f}x, past the {hi} ceiling"


def test_levelling_matches_a_curve_not_just_a_brightness():
    """The halves differ by an enhancement RAMP, so level alone won't join them.

    Modelled on the live 10.3 um measurement (2026-08-11): over the same ground
    CIRA's IR ramp spanned 73..164 counts where EUMETView's spanned 23..150 --
    3.2x apart at the dark end, 1.1x at the bright end. Correcting brightness
    alone moved the mean quantile gap 43 -> 39 counts, which changed how the map
    looked without joining the halves."""
    rng = np.random.default_rng(11)
    h, w = 200, 300
    scene = rng.uniform(0.0, 1.0, size=(h, w))

    def rgba(lo, hi):
        a = np.zeros((h, w, 4), np.uint8)
        a[..., :3] = (lo + scene * (hi - lo)).round().astype(np.uint8)[..., None]
        a[..., 3] = 255
        return a

    base, fill = rgba(73, 164), rgba(23, 150)      # same scene, different ramps
    both = np.ones((h, w), bool)
    qs = [10, 25, 50, 75, 90]

    def gap(a):
        lum = lambda x: x[..., :3].astype(float).mean(axis=2)[both]
        return float(np.abs(np.percentile(lum(a), qs)
                            - np.percentile(lum(base), qs)).mean())

    # What a brightness-only correction would manage, for contrast.
    ratio = float(np.median(fill[..., :3])) and (
        float(np.median(base[..., :3])) / float(np.median(fill[..., :3])))
    scaled = fill.copy()
    scaled[..., :3] = np.clip(fill[..., :3].astype(float) * ratio,
                              0, 255).round().astype(np.uint8)

    before, gain_only, after = gap(fill), gap(scaled), gap(sector_map._level_to(
        base, fill, both))
    assert after < 3.0, f"ramps still {after:.1f} counts apart"
    assert after < gain_only / 4, (
        f"no better than brightness alone ({after:.1f} vs {gain_only:.1f})")
    assert before > 20.0, "test scene no longer models the measured mismatch"


def test_blend_view_pair_levels_before_apportioning():
    """The whole-map gap-fill path gets a levelled fill too, not just the
    feathered geometry crossover."""
    base, fill = _two_bird_pair(0.75)
    base[:, 150:, 3] = 0                       # base blind over the right half
    dark_before = float(np.median(fill[:, 150:, :3]))
    # radii unknown -> _fill_gap fallback
    assert sector_map._blend_view_pair(base, None, fill, None)
    painted = float(np.median(base[:, 150:, :3]))
    assert painted > dark_before * 1.2, "gap fill painted the unlevelled raster"


def _stub_eumetview(monkeypatch, publish_every=1, cadence=10, cov=0.9):
    """Stand in for the WMS: a distinct raster per PUBLISHED slot, and -- as the
    real service does -- the newest published raster for any slot after it."""
    import datetime as _dt
    anchor = _dt.datetime(2026, 8, 11, 5, 30)
    served = []

    def _raster(slot_ix):
        a = np.zeros((40, 60, 4), np.uint8)
        a[..., :3] = (slot_ix * 7) % 251
        a[..., 3] = np.where(np.arange(60)[None, :] < 60 * cov, 255, 0)
        return a

    def _frame(cfg, extent, w, h, when):
        served.append(when)
        back = int((anchor - when).total_seconds() // 60) // cadence
        return _raster((back // publish_every) * publish_every), "MTG-I GeoColour"

    monkeypatch.setattr(sector_map, "_eumetview_frame", _frame)
    monkeypatch.setattr(sector_map, "_eumetview_walk",
                        lambda cfg, e, w, h, sid=None:
                        (_raster(0), anchor, "MTG-I GeoColour"))
    monkeypatch.setattr(sector_map, "_eumetview_cov", {})
    return anchor, served


def test_eumetview_bird_returns_a_real_loop(monkeypatch):
    """The Meteosat half of a composite picker must animate.

    Regression: this path had no loop -- it answered with the single newest
    frame -- so _nearest_frame handed that one frame to every frame of the GOES
    loop and half the map sat still while weather moved on the other side."""
    _stub_eumetview(monkeypatch)
    fr = sector_map.fetch_map_imagery_loop("meteosat-0deg", [-95, 20, 0, 60],
                                           700, 370, num_frames=6)
    assert len(fr) == 6, f"got {len(fr)} frames, not a full-length loop"
    assert [f[1] for f in fr] == sorted(f[1] for f in fr), "not oldest -> newest"
    shots = {hashlib_md5(f[0]) for f in fr}
    assert len(shots) == 6, f"only {len(shots)} distinct frames in a 6-frame loop"


def test_eumetview_loop_drops_repeats_and_keeps_the_earliest_slot(monkeypatch):
    """A slot the WMS hasn't published yet comes back as the previous raster.
    Those must not enter the loop as separate frames stamped with a time whose
    imagery they aren't."""
    anchor, _served = _stub_eumetview(monkeypatch, publish_every=2)   # 20-min mosaic
    fr = sector_map.fetch_map_imagery_loop("meteosat-0deg", [-95, 20, 0, 60],
                                           700, 370, num_frames=4)
    assert len({hashlib_md5(f[0]) for f in fr}) == len(fr), "repeats survived"
    stamps = [f[1] for f in fr]
    assert len(fr) == 4, f"reach did not make the count up: {stamps}"
    # Published every 20 min, so kept slots are 20 min apart -- and each is the
    # EARLIER of the pair that served that raster.
    mins = [int(s[11:13]) * 60 + int(s[14:16]) for s in stamps]
    assert all(b - a == 20 for a, b in zip(mins, mins[1:])), stamps


def test_eumetview_loop_survives_a_dead_service(monkeypatch):
    """No newest frame at all -> empty list, and the caller falls back to the
    other bird rather than raising into the picker rebuild."""
    monkeypatch.setattr(sector_map, "_eumetview_walk",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("502")))
    assert sector_map.fetch_map_imagery_loop(
        "meteosat-0deg", [-95, 20, 0, 60], 700, 370, num_frames=6) == []
    monkeypatch.setattr(sector_map, "_eumetview_walk", lambda *a, **k: None)
    assert sector_map.fetch_map_imagery_loop(
        "meteosat-0deg", [-95, 20, 0, 60], 700, 370, num_frames=6) == []


def test_composite_loop_frames_land_already_blended(monkeypatch):
    """Every frame the progress callback sees on East+West is already a blend.

    Regression: GOES-18 was fetched as a whole loop of its own AFTER GOES-19's
    finished (127 s cold on a 48-frame Sandwich), so every partial drape until
    then was GOES-East alone -- limb smear over the Northwest that Evan could
    see. It also counted 48 full-disk slots back from its own newest, reaching
    eight hours against the primary's four."""
    ext, w, h = [-127, -55, 22, 58], 64, 32
    stamps = [f"2026-09-16 2{i}:00 UTC" for i in range(4)]
    asked = []

    def _slider_map(sat_id, extent, ow, oh, product=None, ts_override=None,
                    cache_only=False, **_k):
        a = np.zeros((h, w, 4), np.uint8)
        a[..., 3] = 255
        a[..., :3] = 40
        i = int(str(ts_override)[-1])
        return a, stamps[i]

    def _fill(sat_id, extent, ow, oh, product=None, near_ts=None,
              cache_only=False, **_k):
        assert sat_id == "goes-18"
        asked.append(near_ts)
        a = np.zeros((h, w, 4), np.uint8)
        a[..., 3] = 255
        a[..., :3] = 200
        return a, "x", "GeoColor", None

    monkeypatch.setattr(sector_map, "_slider_pick_sector",
                        lambda *a, **k: ("conus", 1.0))
    monkeypatch.setattr(sector_map, "_slider_slots",
                        lambda *a, **k: [3, 2, 1, 0, 9, 8])
    monkeypatch.setattr(sector_map, "fetch_slider_map", _slider_map)
    monkeypatch.setattr(sector_map, "fetch_map_imagery", _fill)
    seen = []

    def _progress(n, total, landed):
        seen.extend(f[0][0, 0, 0] for f in landed)

    loop = sector_map.fetch_map_imagery_loop_multi(
        ["goes-19", "goes-18"], ext, w, h, "geocolor", num_frames=4,
        progress=_progress)
    assert len(loop) == 4
    # The NW corner is GOES-18's side: nothing that landed is East's 40 there.
    assert seen and all(v > 40 for v in seen), seen
    # One fill fetch per frame, each aimed at that frame's own scan minute.
    assert sorted(asked) == sorted(sector_map._slot_of(s) for s in stamps)


def hashlib_md5(a):
    import hashlib
    return hashlib.md5(np.ascontiguousarray(a[..., :3]).tobytes()).hexdigest()


def test_meteosat_ir_asks_for_the_enhanced_style():
    """Both halves of a composite bird must be the same KIND of IR.

    GeoServer publishes three styles against mtg_fd:ir105_hrfi and defaults to
    none of them, so the Meteosat half came back plain greyscale next to
    SLIDER's rainbow-enhanced band_13 half. style_02 is the ramp that matches
    (measured 2026-08-11: coloured pixels 5.19% against band_13's 5.54%, hue
    histograms 80% overlapping); style_01 is a purple/magenta palette."""
    for code in ("14", "114"):
        cfg, missing = sector_map._eumetview_cfg_for("meteosat-0deg", code)
        day = cfg[0]
        assert isinstance(day, tuple), f"code {code} asks for no style: {day!r}"
        layer, style = day
        assert layer == "mtg_fd:ir105_hrfi"
        assert style.endswith("style_02"), style
        assert missing is None

    # A code with no style stays a bare layer name.
    cfg, _ = sector_map._eumetview_cfg_for("meteosat-0deg", "2")
    assert cfg[0] == "mtg_fd:vis06_hrfi"
    # And the default view is untouched -- GeoColour is already colour.
    cfg, _ = sector_map._eumetview_cfg_for("meteosat-0deg", None)
    assert cfg[0] == "mtg_fd:rgb_geocolour"


def test_getmap_sends_the_style_it_was_given(monkeypatch):
    """A (layer, style) pair has to reach the WMS as STYLES, or the enhancement
    silently falls back to the plain grey default."""
    import datetime as _dt
    sent = {}

    class _Resp:
        headers = {"Content-Type": "image/png"}
        content = None

    def _fake_get(url, **kw):
        sent.update(kw.get("params", {}))
        raise RuntimeError("stop here -- params captured")

    # Every fetch in the module goes through the one pooled keep-alive session
    # (sector_map._slider_http), not through requests.get -- see the note on
    # _slider_session. Standing in for the session is what patches the door.
    class _Sess:
        get = staticmethod(_fake_get)

    monkeypatch.setattr(sector_map, "_slider_http", lambda: _Sess())
    when = _dt.datetime(2026, 8, 11, 5, 30)
    for layer, want_layer, want_style in (
            (("mtg_fd:ir105_hrfi", "sty"), "mtg_fd:ir105_hrfi", "sty"),
            ("mtg_fd:vis06_hrfi", "mtg_fd:vis06_hrfi", "")):
        sent.clear()
        try:
            sector_map._eumetview_getmap(layer, [-95, 20, 0, 60], 64, 64, when)
        except RuntimeError:
            pass
        assert sent.get("layers") == want_layer, sent.get("layers")
        assert sent.get("styles") == want_style, sent.get("styles")


def test_getmap_never_asks_past_what_eumetview_has_ingested(monkeypatch,
                                                           tmp_path):
    """EUMETView matches TIME to the NEAREST scan it has, silently: measured
    2026-09-29, MTG GeoColour at 12:40 came back byte-identical to 12:30
    while 12:40 was still being ingested. The disk cache kept that picture
    under 12:40 for three hours, and the globe loop read it back as the
    12:40 bucket -- the Meteosat share standing still while the rest of the
    world moved. The layer's capabilities say what it has: a time past that
    is never asked, the newest itself is kept only PROVISIONALLY (it may be
    mid-ingest), and once a later scan exists it is fetched again for good."""
    import datetime as _dt
    import io
    import os
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGBA", (8, 8), (0, 0, 220, 255)).save(buf, "PNG")
    png = buf.getvalue()
    newest = {"t": "2026-09-29T12:30:00.000Z"}
    asked = []

    class _Resp:
        def __init__(self, text="", content=b"", ctype="text/xml"):
            self.text, self.content = text, content
            self.headers = {"Content-Type": ctype}

    def _get(url, **kw):
        req = (kw.get("params") or {}).get("request")
        asked.append(req)
        if req == "GetCapabilities":
            return _Resp(text='<Dimension name="time" units="ISO8601" '
                              'nearestValue="1">2024-09-23T00:00:00.000Z/'
                              '%s/PT10M</Dimension>' % newest["t"])
        return _Resp(content=png, ctype="image/png")

    class _Sess:
        get = staticmethod(_get)

    monkeypatch.setattr(sector_map, "_slider_http", lambda: _Sess())
    monkeypatch.setattr(sector_map, "_SLIDER_DISK_DIR", str(tmp_path))
    monkeypatch.setattr(sector_map, "_eumetview_newest_memo", {})
    monkeypatch.setattr(sector_map, "_eumetview_deadline_all", None)
    layer, box = "mtg_fd:rgb_geocolour", [-20, 20, 10, 50]
    t1230 = _dt.datetime(2026, 9, 29, 12, 30)
    assert sector_map._eumetview_newest(layer) == t1230

    def _files():
        return sorted(os.listdir(os.path.join(str(tmp_path), "eumetview")))

    del asked[:]
    assert sector_map._eumetview_getmap(
        layer, box, 8, 8, t1230 + _dt.timedelta(minutes=10)) is None
    assert asked == [], "a scan the server does not have was asked for"
    assert sector_map._eumetview_getmap(layer, box, 8, 8, t1230) is not None
    assert asked == ["GetMap"]
    assert [f.endswith(".fresh.png") for f in _files()] == [True], \
        "the newest scan was kept as if it were final"
    # the feed moves on: the scan that was newest is fetched once more and
    # kept for good, and after that it is a disk hit
    newest["t"] = "2026-09-29T12:40:00.000Z"
    sector_map._eumetview_newest_memo.clear()
    del asked[:]
    assert sector_map._eumetview_getmap(layer, box, 8, 8, t1230) is not None
    assert sector_map._eumetview_getmap(layer, box, 8, 8, t1230) is not None
    assert asked == ["GetCapabilities", "GetMap"], asked
    assert sorted(f.endswith(".fresh.png") for f in _files()) == \
        [False, True]


# --- the Sandwich, blended out of two SLIDER pyramids ------------------------


def test_the_sandwich_is_blended_where_both_ingredients_exist():
    """CIRA publishes no sandwich, so the map builds one -- but only for a bird
    whose GeoColor and clean-window pyramids are both there. Everywhere else
    the old apology still has to reach the caption."""
    for sat in ("goes-19", "goes-18", "himawari"):
        pid, label, missing = sector_map._slider_product_for(sat, "204")
        assert pid == sector_map._SLIDER_SANDWICH
        assert missing is None                  # nothing to apologise for now
        assert "Sandwich" in label

    # Meteosat comes off EUMETView here: no counts to read, no blend.
    pid, label, missing = sector_map._slider_product_for("meteosat-0deg", "204")
    assert pid == sector_map._SLIDER_DEFAULT_PRODUCT
    assert label == "GeoColor"
    assert "Sandwich" in missing                # ... and the caption says so


def test_the_sandwich_runs_on_the_ir_bands_clock():
    """Its slots are the window channel's, so the loop, the sector pick and the
    CONUS/full-disk pairing all walk a list that exists."""
    key = ("goes-18", "band_13", "full_disk")
    sector_map._slider_times[key] = (time.monotonic(), [20260905175021,
                                                        20260905174021])
    try:
        got = sector_map._slider_latest_ts("goes-18", sector_map._SLIDER_SANDWICH)
        assert got == [20260905175021, 20260905174021]
        # A bird with nothing to blend from doesn't invent a clock either.
        assert sector_map._slider_latest_ts(
            "meteosat-9", sector_map._SLIDER_SANDWICH) is None
    finally:
        sector_map._slider_times.clear()


def test_ir_counts_read_back_as_the_color_tables_own_anchors():
    """The blend's whole footing: SLIDER's band tiles are palette PNGs, so the
    index behind the color is still the brightness count. Under the McIDAS
    curve, ircimss2's breaks land on the temperatures CIMSS published them at
    -- which is what says we are reading the scale it was drawn on."""
    anchors = {174: -30.0, 186: -41.0, 196: -51.0, 216: -71.0,
               225: -80.0, 237: -92.0}
    for count, want_c in anchors.items():
        got = float(sector_map._ir_bt_from_counts(np.array([count]))[0]) - 273.0
        assert abs(got - want_c) < 0.51, (count, got, want_c)

    # Continuous across the break, and colder every count of the way up.
    bt = sector_map._ir_bt_from_counts(np.arange(256))
    assert abs(bt[176] - bt[177] - 1.0) < 1e-4
    assert (np.diff(bt) < 0).all()
    assert abs(bt[0] - 330.0) < 1e-4 and abs(bt[255] - 163.0) < 1e-4


def test_the_previews_tint_is_the_products_tint():
    """Over a white base the blend must BE sat._sandwich_rgb -- same color
    table, same feather. A preview that starts tinting at its own temperature
    is a map that disagrees with the product it is previewing."""
    import sat
    counts = np.arange(256, dtype=np.uint8).reshape(1, -1)
    white = np.full(counts.shape + (4,), 255, np.uint8)
    mine = sector_map._sandwich_blend(
        white, counts, np.ones(counts.shape, bool))[..., :3] / 255.0
    theirs = sat._sandwich_rgb(np.ones(counts.shape, dtype=float),
                               sector_map._ir_bt_from_counts(counts))
    assert np.abs(mine - theirs).max() <= 1.0 / 255      # 8-bit rounding only


def test_the_sandwich_only_tints_what_the_ir_actually_covered():
    """A hole in the window channel's block leaves plain GeoColor there. The
    alternative is count 0 read as a temperature and a cold-looking bruise
    across ground the IR never reached."""
    base = np.zeros((4, 4, 4), np.uint8)
    base[..., :3] = 180
    base[..., 3] = 255
    counts = np.full((4, 4), 210, np.uint8)      # about -65 C: full tint
    ok = np.ones((4, 4), bool)
    ok[0, :] = False
    out = sector_map._sandwich_blend(base, counts, ok)
    assert (out[0, :, :3] == 180).all()          # untouched where uncovered
    assert not (out[1:, :, :3] == 180).all()     # tinted where it was
    assert (out[..., 3] == 255).all()            # alpha stays the base's


def test_the_sandwiches_base_is_aged_onto_the_ir_slot(monkeypatch):
    """The two pyramids render on their own schedules. Pair them wrong and the
    tint sits on cloud that has already moved out from under it."""
    asked = {}
    ir_slot = 20260905175021
    sector_map._slider_times[("goes-18", "band_13", "full_disk")] = (
        time.monotonic(), [ir_slot])
    sector_map._slider_times[("goes-18", "geocolor", "full_disk")] = (
        time.monotonic(), [20260905180021, 20260905175030, 20260905174030])

    def fake_counts(sat_id, extent, out_w, out_h, **kw):
        asked["ir"] = kw.get("ts_override")
        return (np.full((3, 3), 210, np.uint8), np.ones((3, 3), bool),
                "2026-09-05 17:50 UTC")

    def fake_warp(sat_id, extent, out_w, out_h, **kw):
        asked["base"] = kw.get("ts_override")
        rgba = np.zeros((3, 3, 4), np.uint8)
        rgba[..., :3], rgba[..., 3] = 200, 255
        return rgba, "2026-09-05 17:50 UTC"

    monkeypatch.setattr(sector_map, "_slider_warp_counts", fake_counts)
    monkeypatch.setattr(sector_map, "_slider_warp", fake_warp)
    try:
        got = sector_map._sandwich_warp("goes-18", [-171, -155, 7, 20], 3, 3)
    finally:
        sector_map._slider_times.clear()
    assert got is not None
    assert asked["ir"] == ir_slot
    # The nearest GeoColor slot to the IR's -- not the newest one going.
    assert asked["base"] == 20260905175030
    assert got[1] == "2026-09-05 17:50 UTC"      # the IR's slot names the frame


def test_an_unpairable_base_is_not_blended_at_all(monkeypatch):
    """The band pyramids run ahead of GeoColor's -- sometimes by a scan CIRA
    never rendered in color. Nearest-slot alone would tint that one with a
    two-hour-old base; the pairing window sends it to an older IR slot
    instead, and failing that, back to the plain frame and its apology."""
    tried = []
    sector_map._slider_times[("goes-18", "band_13", "full_disk")] = (
        time.monotonic(), [20260905200021, 20260905175021])
    sector_map._slider_times[("goes-18", "geocolor", "full_disk")] = (
        time.monotonic(), [20260905175021])

    def fake_counts(sat_id, extent, out_w, out_h, **kw):
        tried.append(kw.get("ts_override"))
        return (np.full((2, 2), 210, np.uint8), np.ones((2, 2), bool),
                "2026-09-05 17:50 UTC")

    def fake_warp(sat_id, extent, out_w, out_h, **kw):
        rgba = np.zeros((2, 2, 4), np.uint8)
        rgba[..., :3], rgba[..., 3] = 200, 255
        return rgba, "2026-09-05 17:50 UTC"

    monkeypatch.setattr(sector_map, "_slider_warp_counts", fake_counts)
    monkeypatch.setattr(sector_map, "_slider_warp", fake_warp)
    try:
        got = sector_map._sandwich_warp("goes-18", [-171, -155, 7, 20], 2, 2)
    finally:
        sector_map._slider_times.clear()
    assert got is not None                       # the 17:50 pair still lands
    assert tried == [20260905175021]             # ... and the 20:00Z cost no fetch

    # And the window is real time, not the digits either side of an hour.
    assert sector_map._slots_pair(20260905175021, 20260905180021)
    assert not sector_map._slots_pair(20260905200021, 20260905175021)


def test_the_full_disk_square_is_the_pyramid_not_the_disk():
    """`half` is how much sky the DISK fills; `span` is how much the tile
    PYRAMID covers. Collapse the two and every map off a bird whose pyramid
    carries a margin is drawn toward nadir by the difference -- which is how
    Himawari-9's coastlines came to sit a quarter degree off northern
    Australia and half a degree off Indochina.

    Both numbers are checked against what they are, not against each other:
    GOES crops its full disk to the limb, so its square IS the disk's
    bounding box; AHI publishes the whole 5500 x 5500 2 km grid, so its square
    is that grid's half-width off CFAC/COFF."""
    import math
    limb = math.asin(6378137.0 / (6378137.0 + sector_map._SLIDER_H))
    for sat in ("goes-19", "goes-18"):
        span = sector_map._SLIDER_GEO[sat]["span"]
        assert abs(span - limb) < 1e-5, (sat, span, limb)

    ahi = math.radians((5500 / 2) * 2 ** 16 / 20466275)   # AHI 2 km FD grid
    him = sector_map._SLIDER_GEO["himawari"]
    assert abs(him["span"] - ahi) < 1e-5, (him["span"], ahi)
    # The margin is real and not a rounding difference: 1.2% of the square.
    assert him["span"] > him["half"] * 1.011

    # And the view has to be built on the pyramid, or none of the above lands.
    for sat, meta in sector_map._SLIDER_GEO.items():
        view = sector_map._slider_view(sat, "full_disk")
        assert abs(view["side"] - 2 * sector_map._SLIDER_H * meta["span"]) < 1.0
        assert abs(view["left"] + view["side"] / 2) < 1.0   # disk-centred square
        assert abs(view["top"] - view["side"] / 2) < 1.0


def test_the_limb_lands_where_the_tiles_show_it():
    """The same fact stated the way the tiles show it. Measured off the zoom-2
    pyramids: the disk fills the GOES square edge to edge, 0.9877 of
    Himawari's, 0.9741 of Meteosat's. That fill is exactly half/span, so it is
    what the pair of constants has to reproduce -- and it is what goes wrong
    if anyone collapses them back into one number."""
    for sat, measured in (("goes-19", 1.0000), ("goes-18", 1.0000),
                          ("himawari", 0.9877), ("meteosat-0deg", 0.9741),
                          ("meteosat-9", 0.9741)):
        meta = sector_map._SLIDER_GEO[sat]
        view = sector_map._slider_view(sat, "full_disk")
        limb_frac = 2 * (sector_map._SLIDER_H * meta["half"]) / view["side"]
        assert abs(limb_frac - measured) < 0.002, (sat, limb_frac, measured)


# --- the instant first paint -------------------------------------------------


def test_the_cache_only_pass_never_reaches_the_network(tmp_path, monkeypatch):
    """The promise the instant paint is built on: cache_only draws from tiles
    already on disk and does not open a socket, however slow or absent the
    network is. If it ever does, the "instant" pass costs a round trip and the
    panel is back to sitting on a loading line."""
    import io as _io
    import numpy as np
    from PIL import Image as PILImage

    monkeypatch.setattr(sector_map, "_SLIDER_DISK_DIR", str(tmp_path))
    monkeypatch.setattr(sector_map, "_slider_tiles", type(
        sector_map._slider_tiles)())
    monkeypatch.setattr(sector_map, "_slider_cached_slots_at", {})

    def _no_network(*a, **k):
        raise AssertionError("the cache-only pass opened a connection")

    monkeypatch.setattr(sector_map, "_slider_http", _no_network)
    monkeypatch.setattr(sector_map, "_slider_latest_ts", _no_network)

    # One slot of the CONUS pyramid's deepest level, laid out the way the
    # cache lays it out -- the slot directory IS how the pass finds the time.
    ts = "20260907182617"
    blob = _io.BytesIO()
    PILImage.fromarray(np.full((625, 625, 3), 120, "uint8")).save(blob, "PNG")
    for ty in range(4):
        for tx in range(4):
            d = (tmp_path / "2026" / "09" / "07" / "goes-19---conus" /
                 "band_13" / ts / "02")
            d.mkdir(parents=True, exist_ok=True)
            (d / f"{ty:03d}_{tx:03d}.png").write_bytes(blob.getvalue())

    assert sector_map._slider_cached_slots(
        "goes-19", "band_13", "conus") == [int(ts)], \
        "the slot list has to come out of the cache's own layout"

    got = sector_map.fetch_map_imagery("goes-19", [-100.0, -80.0, 30.0, 45.0],
                                       600, 400, product="13", cache_only=True)
    assert got is not None, "a fully cached block did not come back"
    assert got[1] == "2026-09-07 18:26 UTC"
    assert got[0].shape == (400, 600, 4)


def _cached_palette_slot(tmp_path, monkeypatch, product, count, ts):
    """One CONUS slot of `product` on disk as SLIDER ships a band: a palette
    PNG whose index is the brightness count, under a palette that is NOT the
    house one (every entry mid-grey), so a drape that shows the palette
    rather than the count reads plainly wrong."""
    import io as _io
    import numpy as np
    from PIL import Image as PILImage

    monkeypatch.setattr(sector_map, "_SLIDER_DISK_DIR", str(tmp_path))
    monkeypatch.setattr(sector_map, "_slider_tiles", type(
        sector_map._slider_tiles)())
    monkeypatch.setattr(sector_map, "_slider_cached_slots_at", {})
    monkeypatch.setattr(sector_map, "_slider_unpaletted", set())
    im = PILImage.fromarray(np.full((625, 625), count, "uint8"), "P")
    im.putpalette([128] * 768)
    blob = _io.BytesIO()
    im.save(blob, "PNG")
    d = (tmp_path / ts[:4] / ts[4:6] / ts[6:8] / "goes-19---conus" / product
         / ts / "02")
    d.mkdir(parents=True, exist_ok=True)
    for ty in range(4):
        for tx in range(4):
            (d / f"{ty:03d}_{tx:03d}.png").write_bytes(blob.getvalue())


def test_a_thermal_band_wears_its_legends_scale(tmp_path, monkeypatch):
    """The flat map's WV / IR / ozone drape is drawn on the SAME scale its
    colorbar shows, off the tiles' counts -- not CIRA's palette under a
    FrostByte key (Evan, 2026-09-24: "give this satellite product the color
    table in the colorbar")."""
    import numpy as np
    for code, product, count in (("9", "band_09", 166), ("14", "band_13", 200),
                                 ("12", "band_12", 150)):
        _cached_palette_slot(tmp_path, monkeypatch, product, count,
                             "20260907182617")
        got = sector_map.fetch_map_imagery(
            "goes-19", [-100.0, -80.0, 30.0, 45.0], 600, 400, product=code,
            cache_only=True)
        assert got is not None, code
        rgba = got[0]
        on = rgba[..., 3] > 0
        assert on.any(), code
        spec = sector_map._flat_colorbar_spec(product, got[2])
        assert spec[0] == "bar", code
        bt_c = float(sector_map._ir_bt_from_counts(count)) - 273.15
        want = np.round(np.asarray(spec[1](spec[2](bt_c)))[:3] * 255.0)
        assert np.abs(rgba[on][:, :3].astype(int) - want).max() <= 1, \
            (code, rgba[on][0], want)


def test_a_thermal_band_without_counts_keeps_the_picture(tmp_path,
                                                          monkeypatch):
    """A band whose tiles arrive as plain RGB has no counts to read; it drapes
    the picture it was given rather than dropping to GeoColor."""
    import io as _io
    import numpy as np
    from PIL import Image as PILImage

    _cached_palette_slot(tmp_path, monkeypatch, "band_09", 166,
                         "20260907182617")
    blob = _io.BytesIO()
    PILImage.fromarray(np.full((625, 625, 3), 77, "uint8")).save(blob, "PNG")
    for f in tmp_path.rglob("*.png"):
        f.write_bytes(blob.getvalue())
    got = sector_map.fetch_map_imagery("goes-19", [-100.0, -80.0, 30.0, 45.0],
                                       600, 400, product="9", cache_only=True)
    assert got is not None and got[2].startswith("Mid-Level WV"), got
    on = got[0][..., 3] > 0
    assert on.any() and (got[0][on][:, :3] == 77).all()


def test_two_birds_on_one_scale_are_not_relevelled():
    """_level_to re-exposes the second disk to match the first. On a band
    drawn from counts the two already agree, and a brightness affine would
    move a pixel to another temperature's color."""
    assert sector_map._one_scale(("goes-19", "goes-18"), "9")
    assert sector_map._one_scale(("goes-18", "himawari"), "14")
    assert not sector_map._one_scale(("goes-19", "goes-18"), "2")
    assert not sector_map._one_scale(("goes-19", "meteosat-0deg"), "14")


def test_a_cache_miss_stays_a_miss_instead_of_downloading(tmp_path,
                                                          monkeypatch):
    """The other half: a block the cache cannot complete returns None rather
    than quietly falling through to a fetch. The live pass behind it is what
    downloads."""
    monkeypatch.setattr(sector_map, "_SLIDER_DISK_DIR", str(tmp_path))
    monkeypatch.setattr(sector_map, "_slider_cached_slots_at", {})
    monkeypatch.setattr(sector_map, "_slider_http", lambda: 1 / 0)
    monkeypatch.setattr(sector_map, "_slider_latest_ts",
                        lambda *a, **k: 1 / 0)
    got = sector_map.fetch_map_imagery("goes-19", [-100.0, -80.0, 30.0, 45.0],
                                       600, 400, product="13", cache_only=True)
    assert got is None


def test_the_block_holds_its_zoom_when_the_link_times_out(monkeypatch):
    """A tile that timed out is not a tile that does not exist. The walk down
    the pyramid is for a level the service does not publish; spending it on a
    busy link drapes the map two levels coarse and says nothing about why."""
    seen = []

    def _tiles(sat_id, product, ts, zoom, *a, **kw):
        seen.append(zoom)
        report = kw.get("report")
        if report is not None:
            report["transport"] = True          # every attempt times out
        return None

    monkeypatch.setattr(sector_map, "_slider_fetch_tiles", _tiles)
    monkeypatch.setattr(sector_map, "_slider_latest_ts",
                        lambda *a, **k: [20260907182617])
    assert sector_map._slider_block("goes-19", (0.4, 0.5, 0.4, 0.5),
                                    target_px=1200, product="band_13",
                                    sector="conus") is None
    # Two passes at the level it wanted before any resolution is given up.
    assert seen[:2] == [seen[0], seen[0]], seen
    assert seen[0] == sector_map._SLIDER_CONUS_MAX_ZOOM, seen


def test_the_whole_conus_scan_gets_the_pyramids_deepest_level():
    """The CONUS view's sharpness, stated in source pixels.

    GOES CONUS publishes to zoom 2 and no further: a 4 x 4 grid of 625 px
    tiles. A map framed on the whole scan therefore needs all sixteen or it
    cannot have that level -- and at a twelve-tile ceiling it fell to zoom 1,
    1250 px stretched across a 1300 px panel. That is not a subtle loss; it is
    the soft, upscaled look, caused by a number and not by the satellite."""
    seen = []

    def _tiles(sat_id, product, ts, zoom, ty0, ty1, tx0, tx1, **kw):
        seen.append((zoom, (ty1 - ty0 + 1) * (tx1 - tx0 + 1)))
        return None

    orig_tiles = sector_map._slider_fetch_tiles
    orig_ts = sector_map._slider_latest_ts
    sector_map._slider_fetch_tiles = _tiles
    sector_map._slider_latest_ts = lambda *a, **k: [20260907182617]
    try:
        for cap, want_zoom, want_tiles in ((12, 1, 4),
                                           (sector_map._SLIDER_BLOCK_TILES,
                                            2, 16)):
            seen.clear()
            sector_map._slider_block("goes-19", (0.0, 1.0, 0.0, 1.0),
                                     target_px=1300, max_tiles=cap,
                                     product="band_13", sector="conus")
            assert seen[0] == (want_zoom, want_tiles), (cap, seen[0])
    finally:
        sector_map._slider_fetch_tiles = orig_tiles
        sector_map._slider_latest_ts = orig_ts

    # 2500 px of scan under a 1300 px panel, against 1250 before.
    assert sector_map._SLIDER_BLOCK_TILES >= 16


def test_a_new_scan_costs_one_frame_not_the_loop(monkeypatch):
    """The auto-refresh hands the loop the frames it already holds; only the
    slot nobody has yet is fetched. A fallback frame is fetched again, since
    the product may have rendered since."""
    calls = []

    def _fetch(sat, ext, w, h, product=None, ts_override=None, **k):
        calls.append(ts_override)
        t = ts_override
        return ("new", f"{t[:4]}-{t[4:6]}-{t[6:8]} {t[8:10]}:{t[10:12]} UTC")

    monkeypatch.setattr(sector_map, "_slider_product_for",
                        lambda s, p: ("band_13", "IR", None))
    monkeypatch.setattr(sector_map, "_slider_pick_sector",
                        lambda *a, **k: ("conus", 1.0))
    monkeypatch.setattr(sector_map, "_slider_slots", lambda *a, **k: [
        "20260916203117", "20260916202617", "20260916202117",
        "20260916201617"])
    monkeypatch.setattr(sector_map, "fetch_slider_map", _fetch)
    held = [("held", "2026-09-16 20:16 UTC", "IR", None),  # pushed off the end
            ("held", "2026-09-16 20:21 UTC", "IR", "Visible"),  # a fallback
            ("held", "2026-09-16 20:26 UTC", "IR", None)]
    out = sector_map.fetch_map_imagery_loop(
        "goes-19", [0, 1, 0, 1], 10, 10, "14", num_frames=3, reuse=held,
        progress=lambda *a: None)
    assert sorted(calls) == ["20260916202117", "20260916203117"]
    assert [f[0] for f in out] == ["new", "held", "new"]


def test_a_new_mrms_scan_joins_the_radar_loop(monkeypatch):
    """The radar map's refresh adds the newest scan to the loop that is up
    instead of draping it alone, and reuses the frames it already drew."""
    import types
    import radar_mrms

    grids = [(None, None, "rgba", f"2026-09-16 20:{m:02d} UTC")
             for m in (30, 32, 34)]

    def _frames(ext, n_frames, product, domain, on_frame, keep_going):
        on_frame(*grids[-1])
        return grids

    monkeypatch.setattr(radar_mrms, "domain_for_extent", lambda e: "")
    monkeypatch.setattr(radar_mrms, "panel_frames", _frames)
    resampled = []
    monkeypatch.setattr(sector_map, "resample_rgba_to_extent",
                        lambda rgba, lo, la, ext, w, h:
                        resampled.append(1) or np.zeros((4, 4, 4), np.uint8))
    emitted = []
    fake = types.SimpleNamespace(
        _alive=True, _img_token=7,
        _MRMS_PANEL_PRODUCT=sector_map.RadarMapDialog._MRMS_PANEL_PRODUCT,
        _emit_imagery=lambda out, cap, tok: emitted.append(out))
    label = radar_mrms.PRODUCT_TITLE.get(fake._MRMS_PANEL_PRODUCT,
                                         "Reflectivity")
    ident = f"NOAA MRMS CONUS · {label}"
    prior = {(ident, ts): ("pairs", "cap", (ident, ts, ""))
             for ts in ("2026-09-16 20:28 UTC", "2026-09-16 20:30 UTC",
                        "2026-09-16 20:32 UTC")}
    loop = sector_map.RadarMapDialog._mrms_loop(
        fake, "main", [0, 1, 0, 1], 4, 4, 3, "", 7, prior=prior)

    assert len(resampled) == 1                    # only the new scan is drawn
    assert [sector_map._anim_frame_ts(f) for f in emitted[0]] == [
        "2026-09-16 20:30 UTC", "2026-09-16 20:32 UTC", "2026-09-16 20:34 UTC"]
    assert [sector_map._anim_frame_ts(f) for f in loop] == [
        "2026-09-16 20:30 UTC", "2026-09-16 20:32 UTC", "2026-09-16 20:34 UTC"]


# --- what the loop SHIPS, told by the tiles it was drawn from ----------------
# Stubbed at the transport and nowhere above it -- the tile files on disk and
# the HTTP session -- so the zoom walk, the CONUS fill, the loop's `reuse` and
# _refresh_imagery's seeding all run as they ship. A tile's gray level says
# where it came from, so a frame's brightness says which tiles made it.
# test_a_new_scan_costs_one_frame_not_the_loop stubs the whole warp and cannot
# see any of that.

_SLOTS_10_MIN = [int((dt.datetime(2026, 9, 16, 12, 0)
                      - dt.timedelta(minutes=10 * i)).strftime("%Y%m%d%H%M%S"))
                 for i in range(24)]


class _SliderTransport:
    """A disk and a network for SLIDER tiles. `on_disk(product, sector, zoom)`
    and `served(...)` answer a gray level, or None for no tile there;
    `disk_slots`, if given, is the only slots the disk holds anything for.
    Every request waits `delay_s`, and `on_get(key)` sees it go out."""

    def __init__(self, monkeypatch, on_disk, served, disk_slots=None,
                 delay_s=0.0, on_get=None):
        import collections
        import io
        import re
        import threading
        from PIL import Image as PILImage

        self.asked = collections.Counter()      # (product, sector, zoom) -> n
        self.asked_slots = collections.Counter()
        self.lock = threading.Lock()
        pngs, disk = {}, {}

        def png(level, sector):
            px = 625 if sector == "conus" else 678
            if (level, px) not in pngs:
                b = io.BytesIO()
                PILImage.fromarray(np.full((px, px, 3), level, np.uint8)).save(
                    b, "PNG")
                pngs[(level, px)] = b.getvalue()
            return pngs[(level, px)]

        def parse(url):
            m = re.search(r"---(\w+)/(\w+)/\d{14}/(\d\d)/\d{3}_\d{3}\.png$", url)
            return m.group(2), m.group(1), int(m.group(3))

        def slot(url):
            return int(re.search(r"/(\d{14})/\d\d/", url).group(1))

        def read(url):
            if url in disk:
                return disk[url]
            if disk_slots is not None and slot(url) not in disk_slots:
                return None
            product, sector, zoom = parse(url)
            level = on_disk(product, sector, zoom)
            return None if level is None else png(level, sector)

        def write(url, blob):
            disk[url] = blob

        transport = self

        class _Resp:
            def __init__(self, level, sector):
                self.status_code = 200 if level is not None else 404
                self.headers = {"Content-Type": "image/png"
                                if level is not None else "text/html"}
                self.content = png(level, sector) if level is not None else b""

        class _Session:
            def get(self, url, timeout=None, **_k):
                key = parse(url)
                with transport.lock:
                    transport.asked[key] += 1
                    transport.asked_slots[slot(url)] += 1
                if on_get is not None:
                    on_get(key)
                if delay_s:
                    time.sleep(delay_s)
                return _Resp(served(*key), key[1])

        session = _Session()
        monkeypatch.setattr(sector_map, "_slider_disk_read", read)
        monkeypatch.setattr(sector_map, "_slider_disk_write", write)
        monkeypatch.setattr(sector_map, "_slider_http", lambda: session)
        monkeypatch.setattr(sector_map, "_slider_slots",
                            lambda sat, product, sector, cache_only=False:
                            list(_SLOTS_10_MIN))
        monkeypatch.setattr(sector_map, "_slider_tiles",
                            type(sector_map._slider_tiles)())
        monkeypatch.setattr(sector_map, "_slider_tile_px", {})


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
        import types
        self.bird_combo = types.SimpleNamespace(currentText=lambda: "Test Bird")
        self._geo_panel = types.SimpleNamespace(extent=list(extent), width=w,
                                                height=h)
        self._sat_id = sat_id
        self._num_frames = frames
        self._product_code = product
        self._img_token = 0
        self.emitted = []                       # (token, frames)
        self.worker = None

    def _imagery_ids_for_bird(self, bird):
        return [self._sat_id]

    def _cached_frame(self, key):
        return None

    def _cache_frame(self, *a, **k):
        pass

    def _emit_imagery(self, pairs, caption, token):
        self.emitted.append((token, pairs))

    def _emit_note(self, text, token):
        pass

    def _fetch_soon(self, worker, loading, debounce_ms=0):
        self.worker = worker

    def build(self):
        """What _start_imagery does before its thread: the worker, and a
        token that is now the current one."""
        sector_map.SatSectorMapDialog._refresh_imagery(self, force=True)
        self._img_token += 1
        return self._img_token, self.worker


def _drawn(frame):
    """A player frame's picture as (H, W, 3); transparent pixels read black."""
    return sector_map._qimage_to_array(frame[0][0][1])


def _tone(frame):
    a = _drawn(frame)
    return int(round(float(a[..., 0][a.sum(axis=-1) > 0].mean())))


_JAPAN = [123.0, 152.0, 26.4, 49.6]          # a Himawari sector, drilled into


def test_a_drilled_in_loop_ships_the_zoom_it_asked_for(monkeypatch):
    """Drilling into a sector from the index view must not keep the index's
    tiles, upscaled.

    Regression: the cache-only pass walked DOWN the pyramid, found the zoom-2
    blocks the index view had left on disk, and returned them as this sector's
    frames. The live loop then held those (matched on the slot alone) and
    never asked for the zoom-3 tiles, and the sharp live still was dropped
    because its slot was already built -- so a loop captioned as fetched at
    this sector's own extent stayed soft until its slots aged out."""
    net = _SliderTransport(
        monkeypatch,
        on_disk=lambda p, s, z: 60 if z <= 2 else None,   # the index view's
        served=lambda p, s, z: 200 if z >= 3 else 60)
    m = _SatMapStandIn("himawari", _JAPAN, 800, 640, frames=4)
    token, work = m.build()
    frames = work(token)
    assert len(frames) == 4
    assert [_tone(f) for f in frames] == [200] * 4, "soft index tiles shipped"
    assert net.asked and all(z >= 3 for _p, _s, z in net.asked), dict(net.asked)


def test_a_product_the_cache_lacks_ships_the_live_channel(monkeypatch):
    """A cached GeoColor stand-in is replaced by the channel that was asked for
    the moment the live pass has it.

    Regression: the cache-only pass had no IR tiles, fell back to GeoColor at
    the same timestamps, and seeded the loop with those. The live pass then
    downloaded every IR frame and threw each one away because its slot was
    "already built", and shipped GeoColor under "no live IR Window"."""
    net = _SliderTransport(
        monkeypatch,
        on_disk=lambda p, s, z: 60 if p == "geocolor" else None,
        served=lambda p, s, z: 150 if p == "band_14" else 60)
    m = _SatMapStandIn("himawari", _JAPAN, 800, 640, frames=4, product="14")
    token, work = m.build()
    frames = work(token)
    assert len(frames) == 4
    assert [_tone(f) for f in frames] == [150] * 4, "the stand-in shipped"
    assert not any("no live" in f[1] for f in frames), frames[-1][1]
    assert net.asked[("band_14", "full_disk", 3)] > 0, dict(net.asked)


def test_a_cached_conus_frame_is_not_held_without_its_fill(monkeypatch):
    """A CONUS frame the cache cannot finish -- its full-disk fill north of
    the scan is not on disk -- is not a frame the loop may hold.

    Regression: the cache-only pass returned it with a bald strip across the
    top, leaving the strip to the live fetch; the live fetch held the frame
    instead and never filled it."""
    net = _SliderTransport(
        monkeypatch,
        on_disk=lambda p, s, z: 90 if s == "conus" else None,
        served=lambda p, s, z: 90 if s == "conus" else 220)
    ext = [-100.0, -80.0, 35.0, 55.0]            # reaches past 51 N
    assert 0.55 < sector_map._conus_cover("goes-19", ext) < 0.985
    m = _SatMapStandIn("goes-19", ext, 400, 400, frames=4)
    token, work = m.build()
    frames = work(token)
    assert len(frames) == 4
    for f in frames:
        assert (_drawn(f)[..., 0] == 220).any(), f"{f[1]}: strip never filled"
    assert net.asked[("geocolor", "full_disk", 2)] > 0, dict(net.asked)


def test_a_warm_refresh_still_warps_only_the_new_scan(monkeypatch):
    """The other side of the three above. A cache that DOES hold this view's
    own tiles is still trusted, so a refresh for one new scan downloads one
    block and warps one loop frame, not the whole loop."""
    new = _SLOTS_10_MIN[0]
    net = _SliderTransport(monkeypatch,
                           on_disk=lambda p, s, z: 200,
                           served=lambda p, s, z: 200,
                           disk_slots=set(_SLOTS_10_MIN[1:]))
    real, warped = sector_map.fetch_slider_map, []

    def _counting(*a, **k):
        if not k.get("cache_only") and k.get("ts_override") is not None:
            warped.append(k["ts_override"])         # a loop frame, live
        return real(*a, **k)

    monkeypatch.setattr(sector_map, "fetch_slider_map", _counting)
    m = _SatMapStandIn("himawari", _JAPAN, 800, 640, frames=4)
    token, work = m.build()
    frames = work(token)
    assert [_tone(f) for f in frames] == [200] * 4
    assert warped == [new]
    assert set(net.asked_slots) == {new}


def _loop_tone(frame):
    """A loop tuple's mean gray over the pixels it drew, whether the loop
    hands its picture back as an RGBA array or as an image."""
    pic = frame[0]
    if isinstance(pic, np.ndarray):
        return int(round(float(pic[..., 0][pic[..., 3] > 0].mean())))
    a = sector_map._qimage_to_array(pic)
    return int(round(float(a[..., 0][a.sum(axis=-1) > 0].mean())))


def test_a_loop_reusing_the_cache_pass_still_ships_its_own_zoom(monkeypatch):
    """The promise `reuse` rests on, checked at the loop fetch itself rather
    than through the map's worker: whatever the cache-only pass hands back,
    a live loop given it to reuse ships the zoom it would have fetched.

    Regression: with only the index view's zoom-2 tiles on disk, the cache
    pass walked down the pyramid to them and returned them upscaled under
    each slot's time. The live pass, given those frames, held every one
    (a held frame is matched on its slot alone), never asked for a zoom-3
    tile, and the drilled-in loop stayed soft until its slots aged out."""
    net = _SliderTransport(
        monkeypatch,
        on_disk=lambda p, s, z: 60 if z <= 2 else None,   # the index view's
        served=lambda p, s, z: 200 if z >= 3 else 60)
    frames = 4
    cached = sector_map.fetch_map_imagery_loop_multi(
        ["himawari"], _JAPAN, 800, 640, None, num_frames=frames,
        cache_only=True)
    # Nothing downloaded yet, so a sharp live frame below can only have come
    # from the live pass.
    assert not net.asked, dict(net.asked)
    live = sector_map.fetch_map_imagery_loop_multi(
        ["himawari"], _JAPAN, 800, 640, None, num_frames=frames,
        reuse=cached, progress=lambda *a: None)
    assert len(live) == frames
    assert [_loop_tone(f) for f in live] == [200] * frames, \
        "the cache pass's soft frames were held"
    assert set(net.asked_slots) == set(_SLOTS_10_MIN[:frames]), \
        "a slot was held instead of fetched at its own zoom"
    assert all(z >= 3 for _p, _s, z in net.asked), dict(net.asked)


# --- a superseded build stops ------------------------------------------------


def test_a_superseded_loop_stops_fetching_and_the_new_one_lands_whole(
        monkeypatch):
    """A product change while a loop is still downloading ends that loop's
    downloads there and then, and the build that replaced it runs untouched.

    Regression: the token only gated what a build DELIVERED. Every earlier
    build ran its whole loop to the end and was thrown away on arrival, so a
    reader arrowing through products stacked one 48-frame build per step --
    nine at once in one session's memory dump at 15.6 GB -- all sharing the
    connection ceiling with the loop they were actually waiting on."""
    import threading
    frames, ir_tiles = 12, ("band_14", "full_disk", 3)
    m = _SatMapStandIn("himawari", _JAPAN, 800, 640, frames=frames,
                       product="14")
    ir_token, ir_work = m.build()
    swapped, geo = threading.Event(), {}

    def _on_get(key):
        # Twenty IR tiles in -- the still and a frame or two of the loop --
        # the reader picks GeoColor, which is a new build and a new token.
        if key == ir_tiles and net.asked[key] >= 20 and not swapped.is_set():
            swapped.set()
            m._product_code = None
            geo["build"] = m.build()

    net = _SliderTransport(monkeypatch,
                           on_disk=lambda p, s, z: None,
                           served=lambda p, s, z: 150 if p == "band_14" else 200,
                           delay_s=0.01, on_get=_on_get)
    got = {}
    ir = threading.Thread(target=lambda: got.__setitem__("ir",
                                                         ir_work(ir_token)),
                          daemon=True)
    ir.start()
    assert swapped.wait(60), "the IR build never got going"
    geo_token, geo_work = geo["build"]
    got["geo"] = geo_work(geo_token)
    ir.join(60)
    assert not ir.is_alive()

    # One IR loop is a still and twelve frames of nine tiles each, 117
    # requests. What may still come after the swap is what was already on
    # the wire: no more than the shared connection ceiling.
    full = 9 * (frames + 1)
    assert net.asked[ir_tiles] <= 20 + sector_map._SLIDER_HTTP_CAP < full, \
        dict(net.asked)
    assert got["ir"] is None, "a superseded build still handed back a loop"
    # ...and the build that took over is the whole loop, in its own channel,
    # in everything it put on screen along the way.
    assert len(got["geo"]) == frames
    assert [_tone(f) for f in got["geo"]] == [200] * frames
    for token, drape in m.emitted:
        if token == geo_token:
            assert all(_tone(f) == 200 for f in drape)


def test_an_abandoned_block_is_not_a_missing_one(monkeypatch):
    """A tile block a superseded build walked away from is not a slot still
    uploading or a zoom the service lacks, so it must not send the fetch on
    to an older slot or down a zoom -- each of those is another whole block
    for a map nobody is waiting on."""
    wanted = [True]
    blocks = []
    real = sector_map._slider_fetch_tiles

    def _counting(*a, **k):
        blocks.append(a[3])                       # the zoom it was asked at
        return real(*a, **k)

    def _on_get(key):
        wanted[0] = False               # superseded while its tiles were out

    monkeypatch.setattr(sector_map, "_slider_fetch_tiles", _counting)
    net = _SliderTransport(monkeypatch, on_disk=lambda p, s, z: None,
                           served=lambda p, s, z: 200, delay_s=0.01,
                           on_get=_on_get)
    got = sector_map.fetch_slider_map("himawari", _JAPAN, 800, 640,
                                      keep_going=lambda: wanted[0])
    assert got is None
    assert blocks == [3], blocks                   # one block, no walk
    assert sum(net.asked.values()) <= sector_map._SLIDER_HTTP_CAP


# ---------------------------------------------------------------------------
# The house credit on the bare imagery
#
# Evan, 2026-09-22: every picture that leaves FrostByte carries "Chart by
# Evan J. Lane · FROSTBYTE", and the simple-look satellite and radar frames
# have no header to hold it -- so it closes the strip's own line, in the
# strip's cyan ("make the text cyan blue"). The wording lives in
# fb_banner.LITE_BRAND; sector_map keeps a copy for the no-matplotlib reason
# its caption rule is copied, and these pin the copies to the source.
# ---------------------------------------------------------------------------
def test_the_strip_line_ends_with_the_house_credit():
    import fb_banner
    import fb_databar
    ident, valid = "GOES-East Clean IR", "2026-08-06 22:30 UTC"
    line = fb_databar.strip_line(ident, valid)
    assert line.startswith(fb_databar.bar_text(ident, valid))
    assert line.endswith(fb_banner.LITE_BRAND)
    assert fb_databar._SEP + fb_banner.LITE_BRAND in line
    # The caption itself is untouched -- sector_map's copy is pinned to it.
    assert fb_banner.LITE_BRAND not in fb_databar.bar_text(ident, valid)
    # Off for a strip drawn under a header that already credits it.
    assert fb_databar.strip_line(ident, valid, credit=False) \
        == fb_databar.bar_text(ident, valid)
    # Nothing to caption is still nothing at all: no credit-only strip.
    assert fb_databar.strip_line("", "") == ""


def test_the_drawn_strip_carries_the_credit_in_its_own_cyan():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import fb_banner
    import fb_databar

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.25, 0.9, 0.65])
    fb_databar.draw_on_axes(ax, "GOES-East CONUS - Ch 14",
                            "2026-08-06 22:30 UTC")
    # Still ONE centred line (COD's convention), with the credit on its end.
    assert len(ax.texts) == 1
    t = ax.texts[0]
    assert t.get_text().endswith(fb_banner.LITE_BRAND)
    assert t.get_color() == fb_databar.BANNER_ACCENT
    plt.close(fig)

    fig = plt.figure(figsize=(12, 8))
    ax = fig.add_axes([0.05, 0.25, 0.9, 0.65])
    fb_databar.draw_on_axes(ax, "GOES-East CONUS - Ch 14",
                            "2026-08-06 22:30 UTC", credit=False)
    assert fb_banner.LITE_BRAND not in ax.texts[0].get_text()
    plt.close(fig)


def test_the_sat_header_leaves_the_credit_to_the_header():
    """sat.frost_databar's strip is drawn UNDER _frost_title_header, which
    carries the credit itself -- so that one asks for no credit and the two
    do not say it twice. The bare picture (save_bare_image) draws its own
    strip and keeps it."""
    import inspect
    import sat
    src = inspect.getsource(sat.frost_databar)
    assert "credit=False" in src, src


def test_the_panels_copy_of_the_credit_matches_the_products():
    import fb_banner
    assert sector_map._DATABAR_CREDIT == fb_banner.LITE_BRAND


def test_the_panel_strip_credits_and_gives_the_caption_up_first():
    """The panel's strip ends with the credit like every other one. A tile
    too narrow for the whole line sets smaller and then elides -- and what
    gives its characters up is the CAPTION: the full caption still reads in
    the line under the map, while the credit is only ever on the picture."""
    from PyQt6.QtGui import QFont, QFontMetricsF

    f = QFont("DejaVu Sans Mono")
    f.setPointSizeF(sector_map.MapPanel._BAR_PT_MIN)
    fm = QFontMetricsF(f)
    cap = sector_map._databar_line("GOES-East · Clean IR Window (10.3 µm)",
                                   "2026-08-06 22:30 UTC")
    whole = fm.horizontalAdvance(
        f"{cap}{sector_map._DATABAR_SEP}{sector_map._DATABAR_CREDIT}")

    # Room for everything: the whole line, caption first, credit last.
    wide = sector_map._databar_fit_text(fm, cap, whole + 40)
    assert wide.startswith(cap) and wide.endswith(sector_map._DATABAR_CREDIT)

    # A region tile: the caption is cut, the credit survives whole.
    tight = sector_map._databar_fit_text(fm, cap, whole * 0.6)
    assert tight.endswith(sector_map._DATABAR_CREDIT), tight
    assert not tight.startswith(cap), "the caption was not the part cut"
    assert fm.horizontalAdvance(tight) <= whole * 0.6 + 1.0

    # Narrower than the credit alone: the whole line elides, as it always did.
    crumb = sector_map._databar_fit_text(fm, cap, 60.0)
    assert fm.horizontalAdvance(crumb) <= 61.0
