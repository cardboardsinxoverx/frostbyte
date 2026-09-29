"""The Satellite & Radar globe: the mesoanalysis globe's idea on the
imagery tab.

THE RULES THESE PIN.

1. IMAGERY MODE IS THE PICTURE, NOT A VEIL. The mesoanalysis globe's
   satellite layer is cloud-as-transparency over an analysis; the imagery
   tab's is the full-color GeoColor mosaic, opaque, the product itself.
   Same disks, same windows, same nadir merge, same limb taper -- one
   geometry, two readings -- and the wire says which it is (`opaque`), so
   the viewer draws the picture at 100% and the veil at the house 85%.

2. THE PAGE IS CHROME AND THE SKY IS LIVE. fb_sat_globe bakes a page with
   no weather in it at all; everything worth looking at arrives through
   window.FB_OVERLAY on its own clock. A page that carried imagery would
   peg a ten-minute feed to a page rebuild.

3. THE TWO PANES DO NOT SHARE A BUNDLE. The meso pane's overlay.json is
   cloud mode; this pane's satrad_overlay.json is imagery mode. Adopting
   the other's file would drape the wrong reading without a fetch ever
   failing.

4. THE GLOBE LIVES INSIDE THE SATELLITE AND RADAR PAGES, NOT IN A TAB OF
   ITS OWN (Evan: "I want the globe added to the satellite and radar tabs
   themselves"). Each page's map slot holds the flat sector picker AND a
   host for the ONE shared globe, swapped by visibility -- never a stacked
   wrapper, because picker-state keys widgets by their layout path and
   re-pathing the panels would orphan their saved values. The globe is
   rehomed to whichever page is current, the Tropical tab's borrow.

Three layers of test, the split test_globe_overlays uses: BUILDER (Python,
no network), VIEWER (the emitted page under node), PANEL (Qt, offscreen).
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
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from unittest import mock

# Qt first, at module scope, exactly as test_globe_overlays does it: the
# platform has to be chosen before frostbyte_gui imports, and Qt aborts the
# interpreter -- not the test -- when it cannot get one.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402

import fb_globe_overlays as GO                           # noqa: E402
import fb_sat_globe                                      # noqa: E402
# At module scope, before ANY QApplication can exist: QtWebEngine must be
# imported first or it refuses to load at all, and pytest collects modules
# in file order -- an import left inside a fixture ran after another
# module's collection had already made the application, and every panel
# test errored instead of running (test_storm_globe_gui's own lesson).
import frostbyte_gui                                     # noqa: E402

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")

_APP = None            # the QApplication, kept alive -- see the panel tests
_PANEL = None          # the widgets, closed by _close_widgets on the way out
_GUI = None


@pytest.fixture(scope="module", autouse=True)
def _close_widgets():
    """Tear the web view and the launcher down BEFORE the interpreter goes.

    Not politeness: a QWebEnginePage still alive at exit takes the shared
    profile down with it ("Release of profile requested but WebEnginePage
    still not deleted") and the process ABORTS after the last assertion --
    which in CI reads as a failing test file. test_storm_globe_gui's
    _close_launcher is this same fixture for the same reason.
    """
    yield
    global _PANEL, _GUI
    from PyQt6.QtWidgets import QApplication
    if _PANEL is not None:
        try:
            _PANEL.teardown()
            _PANEL.close()
            _PANEL.deleteLater()
        except Exception:                                     # noqa: BLE001
            pass
        _PANEL = None
    if _GUI is not None:
        try:
            _GUI.close()
        except Exception:                                     # noqa: BLE001
            pass
        _GUI = None
    app = QApplication.instance()
    if app is not None:
        app.processEvents()
        app.processEvents()


# ---------------------------------------------------------------------------
# The builder: the imagery mosaic
# ---------------------------------------------------------------------------
class _FakeSM:
    """sector_map with two birds and no network: one SLIDER disk that
    answers red, one EUMETView disk that answers blue. Enough overlap that
    the nadir merge has a seam to decide."""

    _SLIDER_GEO = {"goes-19": {"lon": -75.2},
                   "meteosat-0deg": {"lon": 0.0}}
    _SANDWICH_PARTS = {"goes-19": ("geocolor", "band_13")}
    _SLIDER_SANDWICH = "fb_sandwich"
    _EUMETVIEW_LAYERS = {
        "meteosat-0deg": ("mtg_fd:rgb_geocolour", "", "MTG-I GeoColour",
                          "", 10)}
    # code 14 (the IR window) resolves to a (layer, style) pair like the
    # real table's; _met_ir_birds must strip the style off
    _EUMETVIEW_BY_CODE = {
        "meteosat-0deg": {"14": (("mtg_fd:channel_ir105", "styled"),)}}
    _DISKS = {"goes-19": (-152.0, 2.0, -81.0, 81.0),
              "meteosat-0deg": (-79.0, 79.0, -81.0, 81.0)}
    # NOAA STAR's sharper CONUS frame: one bird, a sub-box of its disk
    _STAR_DIRS = {"goes-19": "GOES19"}
    _STAR_DOMAIN = [-110.0, -70.0, 20.0, 50.0]

    # the published full-disk slots, newest first -- what the loop pins to:
    # a day of ten-minute scans back from noon, with ONE hole at 11:20, the
    # way CIRA's lists really run (a bucket the loop has to step past)
    _SLOTS = [int((datetime(2026, 9, 6, 12, 0) - timedelta(minutes=10 * i))
                  .strftime("%Y%m%d%H%M%S")) for i in range(144) if i != 4]

    def __init__(self):
        self.slider_calls = []
        self.eumet_calls = []
        self.slot_asks = []
        self.frame_asks = []
        self.counts_calls = []
        self.blend_calls = []
        self.star_calls = []

    def geo_disk_extent(self, sat_id, trim=None):
        return self._DISKS.get(sat_id)

    def star_domain_extent(self, sat_id):
        return (list(self._STAR_DOMAIN)
                if sat_id in self._STAR_DIRS else None)

    def _star_conus_warp(self, sat_id, extent, out_w, out_h, at=None):
        """MAGENTA wherever STAR's domain covers, transparent elsewhere --
        the paste must keep the SLIDER base outside it."""
        self.star_calls.append((sat_id, at))
        rgba = np.zeros((out_h, out_w, 4), dtype="uint8")
        lons = np.linspace(extent[0], extent[1], out_w)[None, :]
        lats = np.linspace(extent[3], extent[2], out_h)[:, None]
        d = self._STAR_DOMAIN
        inside = np.broadcast_to((lons >= d[0]) & (lons <= d[1])
                                 & (lats >= d[2]) & (lats <= d[3]),
                                 (out_h, out_w))
        rgba[inside] = (200, 30, 200, 255)
        return rgba, "2026-09-06 12:00 UTC"

    @staticmethod
    def _ir_bt_from_counts(counts):
        # the real GVAR curve, so the fake's fit plane is in real kelvin
        c = np.asarray(counts, dtype="float32")
        return np.where(c > 176.0, 418.0 - c, 330.0 - c / 2.0)

    def _slider_warp_counts(self, sat_id, extent, out_w, out_h,
                            max_tiles=12, product="band_13",
                            ts_override=None, sector="full_disk"):
        """Counts as a west-to-east ramp: the scene gets COLDER eastward,
        which the fake grey IR below agrees with (cold is bright), so the
        luminance fit has a real relationship to find."""
        self.counts_calls.append((sat_id, product, ts_override))
        lons = np.linspace(extent[0], extent[1], out_w)[None, :]
        counts = np.broadcast_to(60.0 + (lons + 180.0) / 360.0 * 116.0,
                                 (out_h, out_w)).astype("float32")
        ok = np.ones((out_h, out_w), dtype=bool)
        return counts, ok, "2026-09-06 12:00 UTC"

    def _sandwich_blend(self, base_rgba, counts, ok):
        """The house tint, recognizably: cold tops turn pure green."""
        self.blend_calls.append(np.asarray(counts).shape)
        out = np.array(base_rgba, copy=True)
        cold = (np.asarray(counts) > 110.0) & np.asarray(ok, dtype=bool)
        out[cold] = (30, 200, 30, 255)
        return out

    def _slider_latest_ts(self, sat_id, product="geocolor", timeout=12,
                          sector="full_disk"):
        self.slot_asks.append((sat_id, product))
        return list(self._SLOTS)

    def _slider_warp(self, sat_id, extent, out_w, out_h, max_tiles=12,
                     product="geocolor", ts_override=None,
                     sector="full_disk"):
        self.slider_calls.append((sat_id, product, sector, ts_override))
        rgba = np.zeros((out_h, out_w, 4), dtype="uint8")
        rgba[..., 0] = 200
        rgba[..., 1] = 30
        rgba[..., 2] = 30
        rgba[..., 3] = 255
        if ts_override is None:
            return rgba, "2026-09-06 12:00 UTC"
        s = str(ts_override)
        return rgba, (f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]} UTC")

    @staticmethod
    def _eumetview_clamp(w, h):
        return w, h

    def _eumetview_walk(self, cfg, extent, w, h, sat_id):
        self.eumet_calls.append((sat_id, cfg))
        rgba = np.zeros((h, w, 4), dtype="uint8")
        if cfg[2] == "IR":
            # the plain grey IR window: brighter (colder) eastward, in
            # step with _slider_warp_counts' ramp
            lons = np.linspace(extent[0], extent[1], w)[None, :]
            g = np.broadcast_to((lons + 180.0) / 360.0 * 255.0,
                                (h, w)).astype("uint8")
            rgba[..., 0] = g
            rgba[..., 1] = g
            rgba[..., 2] = g
            rgba[..., 3] = 255
            return rgba, datetime(2026, 9, 6, 12, 10), "IR"
        rgba[..., 2] = 220
        rgba[..., 3] = 255
        return rgba, datetime(2026, 9, 6, 12, 10), "GeoColour"

    def _eumetview_frame(self, cfg, extent, w, h, when):
        self.frame_asks.append(when)
        rgba = np.zeros((h, w, 4), dtype="uint8")
        rgba[..., 2] = 220
        rgba[..., 3] = 255
        return rgba, "GeoColour"


@pytest.fixture
def sm(monkeypatch):
    fake = _FakeSM()
    monkeypatch.setitem(sys.modules, "sector_map", fake)
    return fake


def _px(sheet, ext, ppd, lon, lat):
    return sheet[int(round((ext[3] - lat) * ppd)),
                 int(round((lon - ext[0]) * ppd))]


def test_the_imagery_mosaic_is_the_full_picture_not_a_veil(sm):
    """Warm ground vanishes from the cloud mosaic by design; here it is the
    point of the layer. Inside a disk the mosaic is the feed's own pixels at
    full opacity, and ground no bird covers stays transparent rather than
    being invented."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, got, stamps, fits, cov = GO._imagery_mosaic(ext, 2.0)
    assert sorted(got) == ["goes-19", "meteosat-0deg"]
    assert fits == {}, "an imagery mosaic has no luminance fit to make"
    goes = _px(sheet, ext, 2.0, -75.0, 0.0)
    met = _px(sheet, ext, 2.0, 0.0, 0.0)
    empty = _px(sheet, ext, 2.0, 140.0, 0.0)
    assert goes[3] == 255 and goes[0] > 150 > goes[2], \
        "GOES ground is not the feed's own pixels at full opacity"
    assert met[3] == 255 and met[2] > 150 > met[0], \
        "Meteosat ground is not its own rendering"
    assert empty[3] == 0, "ground no bird covers was invented"
    # the SLIDER half was asked for GeoColor off the full disk, unpinned
    assert ("goes-19", "geocolor", "full_disk", None) in sm.slider_calls


def test_the_imagery_seam_is_the_nadir_merge_not_paint_order(sm):
    """GOES is written first and must still lose the ground the Meteosat is
    closer to -- the cloud mosaic's rule, kept: the seam sits where the two
    disks are equally foreshortened."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(ext, 2.0)
    near_met = _px(sheet, ext, 2.0, -20.0, 0.0)     # 20 from MET, 55 from GOES
    near_goes = _px(sheet, ext, 2.0, -60.0, 0.0)    # 15 from GOES, 60 from MET
    assert near_met[2] > 150 > near_met[0], "the far bird kept the pixel"
    assert near_goes[0] > 150 > near_goes[2], "the near bird lost its own"


def test_the_imagery_limb_fades_like_the_cloud_layers(sm):
    """The outer ring of a disk is smeared, foreshortened imagery whichever
    reading is taken off it. Between the fade's two rails the alpha is
    partial; past the far rail the pixel is gone."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(
        ext, 2.0, birds=["goes-19"])
    mid = _px(sheet, ext, 2.0, -75.0, 64.0)         # ~64 deg from nadir
    gone = _px(sheet, ext, 2.0, -75.0, 78.0)        # past the 70-deg rail
    assert 0 < mid[3] < 255, "the limb is not fading"
    assert gone[3] == 0, "the far limb still drew"


def test_the_bird_seams_crossfade_instead_of_stepping(sm):
    """"work on the composites, i want everything to blend in." The old
    merge handed each pixel to the closer bird whole, so two renderings
    met at a hard vertical line. Through FEATHER_DEG of nadir margin the
    two now crossfade: red share falls monotonically west-to-east across
    the seam, is genuinely mixed at its middle, and either side of the
    band each bird still stands alone -- the feather must not smear a
    sharp bird with a foreshortened one far from the seam."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(ext, 2.0)

    def red_share(lon):
        px = _px(sheet, ext, 2.0, lon, 0.0)
        return int(px[0]) - int(px[2])

    mid = _px(sheet, ext, 2.0, -38.0, 0.0)      # the equal-nadir seam
    assert 40 < mid[0] < 170 and 40 < mid[2] < 190, \
        f"the seam is not a blend: {mid}"
    assert mid[3] == 255, "the blend went translucent"
    shares = [red_share(lo) for lo in (-44.0, -41.0, -38.0, -35.0, -32.0)]
    assert shares == sorted(shares, reverse=True), \
        f"the crossfade is not monotone: {shares}"
    assert shares[0] > 100, "the west edge of the band lost its bird"
    assert shares[-1] < -100, "the east edge of the band lost its bird"


def test_the_euro_sandwich_wears_the_house_tint(sm):
    """"the sandwich doesn't wanna work for the euro sat." Now it does,
    and honestly: the Meteosat's grey IR window is fitted onto the
    brightness temperatures the SLIDER pass measured (the cloud layer's
    own bridge), inverted to GVAR counts and handed to sector_map's
    _sandwich_blend -- so the tint the Euro half wears is THE tint, not a
    likeness. Cold Meteosat tops take the enhancement; warm ground keeps
    the bird's own rendering; the fit rides the fits dict for tiles with
    no calibrated bird in the box."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, got, _st, made, _cov = GO._imagery_mosaic(
        ext, 2.0, product="fb_sandwich")
    assert "meteosat-0deg" in got
    # the SLIDER bird's counts were refetched for the fit plane
    assert any(c[1] == "band_13" for c in sm.counts_calls), \
        "the calibrated plane was never measured"
    # the fit was made, with the greyscale convention's negative slope
    assert "meteosat-0deg" in made, "no fit came back for the tiles"
    assert made["meteosat-0deg"][0] < 0
    assert sm.blend_calls, "sector_map's own blend was never reached"
    cold = _px(sheet, ext, 2.0, 20.0, 0.0)      # cold Meteosat top
    warm = _px(sheet, ext, 2.0, -32.0, 0.0)     # warm Meteosat ground
    assert cold[1] > 150 > cold[2], f"the cold top took no tint: {cold}"
    assert warm[2] > 150 > warm[1], f"warm ground was tinted: {warm}"


def test_the_world_record_carries_the_fits(sm, anchored, tmp_path):
    """A focus tile with no calibrated bird in its box inherits the world
    mosaic's fit -- and the world sheet is CACHED, so the fits must ride
    the record like the coverage does, or every such tile would go
    fitless (and the Euro sandwich plain) whenever the world came off
    disk."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, product="sandwich",
                 frame_cache=str(tmp_path))

    def _boom(*a, **k):
        raise AssertionError("the cached world was rebuilt")

    _w, got, _st, fits, _cov = GO._world_pass(
        ext, 2.0, _boom, GO._imagery_source, True, str(tmp_path), 12,
        tag="imgsw")
    assert got, "the world record never came back off disk"
    assert fits.get("meteosat-0deg") and fits["meteosat-0deg"][0] < 0, \
        "the cached world answered without its fits"


def test_a_long_loop_builds_in_installments(sm, anchored, tmp_path):
    """"it can go to 96." A frame is megabytes and a cold 96-frame ask is
    hours of mosaics, so neither all builds nor all ships at once: at
    most FRAME_BUILD_BUDGET uncached buckets are built per pass (newest
    first -- the frames closest to now are the ones read hardest), the
    bundle embeds only the newest FRAME_EMBED_MAX, and the cache DEEPENS
    pass over pass for the panel to stream from."""
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=20,
                       frame_cache=str(tmp_path))
    n_files = len([f for f in os.listdir(str(tmp_path))
                   if f.startswith("sat_img_")])
    assert n_files == GO.FRAME_BUILD_BUDGET, \
        "one pass built more than its budget"
    assert len(out["frames"]) == GO.FRAME_EMBED_MAX
    # newest first: the ready frames are the ones nearest the anchor
    assert out["frames"][-1]["valid"] == "2026-09-06 11:50 UTC"
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=20,
                        frame_cache=str(tmp_path))
    n2 = len([f for f in os.listdir(str(tmp_path))
              if f.startswith("sat_img_")])
    assert n2 == min(19, 2 * GO.FRAME_BUILD_BUDGET), \
        "the second pass did not deepen the cache"
    assert len(out2["frames"]) == GO.FRAME_EMBED_MAX


def test_the_frame_interval_spaces_the_buckets(sm, anchored, tmp_path):
    """NEXLAB's 2n: every second scan. The pinned slots step by two
    buckets, and the bucket files keep their TRUE stamps, so an All loop
    and a 2n loop share every frame they have in common.

    ...and a bucket a painting bird has no scan in is STEPPED PAST, never
    built half-empty. 11:20 is the fake list's hole: that frame used to be
    built with the Meteosat alone carrying it, which on the page was
    GOES-19's share holding still while Europe moved (Evan, 2026-09-29,
    choosing between this and a dimmed share: drop the bucket). The loop
    keeps its length by reaching one step further back, to 11:00."""
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                       frame_cache=str(tmp_path), frame_stride=2)
    pinned = sorted(c[3] for c in sm.slider_calls if c[3] is not None)
    assert pinned == [20260906110000, 20260906114000], \
        f"the stride did not space the buckets past the hole: {pinned}"
    assert sorted(t.minute for t in sm.frame_asks) == [0, 40], \
        "the Meteosat frames were not floored to the strided buckets"
    names = sorted(f for f in os.listdir(str(tmp_path))
                   if f.startswith("sat_img_"))
    assert names == ["sat_img_202609061100.json",
                     "sat_img_202609061140.json"], names
    assert out["loop"]["buckets"] == ["202609061100", "202609061140"]


def test_a_fifteen_minute_bird_in_view_steps_the_loop_by_thirty(
        sm, anchored, tmp_path, monkeypatch):
    """ONE CLOCK PER LOOP (Evan, 2026-09-29: "some clouds move smoother
    than others"). Meteosat-9 scans every 15 minutes; on the ten-minute
    clock its share held one bucket in three while every other share
    moved. With such a bird painting the view the loop steps on 30 -- a
    tick every painting bird has a scan of its own on -- and a view that
    bird does not paint keeps the ten-minute loop."""
    monkeypatch.setattr(sm, "_EUMETVIEW_LAYERS", {
        "meteosat-0deg": ("msg:rgb", "", "MSG", "", 15)})
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=4,
                       frame_cache=str(tmp_path))
    assert out["loop"]["clock"] == 30
    assert out["loop"]["buckets"] == ["202609061030", "202609061100",
                                      "202609061130"]
    assert {t.minute for t in sm.frame_asks} <= {0, 30}, \
        "the Meteosat was asked for a minute it never scans"
    # GOES-19's ground alone: the Meteosat paints none of it
    usa = [-106.0, -66.0, 23.0, 39.0]
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=4,
                        focus=usa, frame_cache=str(tmp_path))
    assert out2["loop"]["clock"] == 10
    assert out2["loop"]["buckets"] == ["202609061130", "202609061140",
                                       "202609061150"]


def test_a_scan_the_feed_has_not_ingested_holds_its_bucket(
        sm, anchored, tmp_path, monkeypatch):
    """The rota builds a bucket minutes after it opens, before most birds
    have published it, and used to keep whatever was newest -- the share
    standing still for as long as the frame lived. EUMETView's own
    capabilities say what it has ingested (sector_map._eumetview_newest):
    a bucket past that is not built at all, and the loop plays up to it.
    A frame drawn off the feed's NEWEST scan plays but is provisional --
    it may have been ingesting -- and is built again once the feed moves
    on."""
    newest = {"t": datetime(2026, 9, 6, 11, 30)}
    monkeypatch.setattr(sm, "_eumetview_newest",
                        lambda layer, cache_only=False: newest["t"],
                        raising=False)
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=4,
                       frame_cache=str(tmp_path))
    # 11:40 and 11:50 wait on the Meteosat; 11:20 is GOES-19's hole
    assert out["loop"]["buckets"] == ["202609061100", "202609061110",
                                      "202609061130"]
    assert not [t for t in sm.frame_asks if t > newest["t"]], \
        "a scan the feed does not have was asked for"
    rec = json.load(open(os.path.join(str(tmp_path),
                                      "sat_img_202609061130.json")))
    assert rec["frame"]["scan"]["fresh"] == ["meteosat-0deg"]
    newest["t"] = datetime(2026, 9, 6, 12, 0)
    del sm.frame_asks[:]
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=4,
                        frame_cache=str(tmp_path))
    assert out2["loop"]["buckets"] == ["202609061130", "202609061140",
                                       "202609061150"]
    assert sorted(t.minute for t in sm.frame_asks
                  if t.hour == 11) == [30, 40, 50], \
        "the provisional 11:30 was not rebuilt once the feed moved past it"


def test_a_share_a_scan_behind_is_held_and_rebuilt(sm, anchored, tmp_path,
                                                   monkeypatch):
    """A torn slot walks back a scan (_torn_frame), and the bucket used to
    keep that bird's previous scan -- its share frozen for a frame. Now
    the frame records which scan each bird painted, a painting bird short
    of its own holds the bucket out of the loop, and the next pass builds
    it again once the slot has healed."""
    real = sm._slider_warp
    torn = {"on": True}

    def _warp(sat_id, extent, w, h, max_tiles=12, product="geocolor",
              ts_override=None, sector="full_disk"):
        rgba, ts = real(sat_id, extent, w, h, max_tiles=max_tiles,
                        product=product, ts_override=ts_override,
                        sector=sector)
        if torn["on"] and ts_override == 20260906115000:
            return rgba, "2026-09-06 11:40 UTC"     # the scan before
        return rgba, ts

    monkeypatch.setattr(sm, "_slider_warp", _warp)
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                       frame_cache=str(tmp_path))
    assert "202609061150" not in out["loop"]["buckets"]
    assert out["loop"]["buckets"] == ["202609061130", "202609061140"]
    torn["on"] = False
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                        frame_cache=str(tmp_path))
    assert out2["loop"]["buckets"] == ["202609061140", "202609061150"], \
        "the healed bucket was not built again"


def test_a_frame_built_for_one_view_is_rebuilt_for_the_next(
        sm, anchored, tmp_path, monkeypatch):
    """A bucket is built once the birds painting THE VIEW have their scans
    out; the others ride along with whatever they had, and Meteosat-9 runs
    over an hour behind the clock. Turn the globe to where that bird paints
    and those frames are short of its own scan -- however old they are --
    so each is built again, now that the scan is out, rather than dropped:
    a loop built over America must not come up empty over the Indian
    Ocean."""
    newest = {"t": datetime(2026, 9, 6, 7, 0)}
    monkeypatch.setattr(sm, "_eumetview_newest",
                        lambda layer, cache_only=False: newest["t"],
                        raising=False)
    real = sm._eumetview_frame

    def _frame(cfg, extent, w, h, when):
        # the WMS has nothing past what it has ingested
        return None if when > newest["t"] else real(cfg, extent, w, h, when)

    monkeypatch.setattr(sm, "_eumetview_frame", _frame)
    usa = [-106.0, -66.0, 23.0, 39.0]
    kw = dict(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=5,
              frame_cache=str(tmp_path), frame_stride=6)
    out = GO.satellite(focus=usa, **kw)
    hourly = ["202609060800", "202609060900", "202609061000",
              "202609061100"]
    assert out["loop"]["buckets"] == hourly
    newest["t"] = datetime(2026, 9, 6, 12, 0)
    del sm.frame_asks[:]
    out2 = GO.satellite(**kw)                 # every bird paints now
    assert out2["loop"]["buckets"] == hourly, \
        "frames short of a newly painting bird's scan were dropped"
    assert sorted(t.hour for t in sm.frame_asks if t.minute == 0) \
        == [8, 9, 10, 11]


def test_the_layers_ship_their_own_colorbars(sm, tmp_path):
    """The sandwich carries its temperature key and the radar its dBZ
    ladder, both baked from the products' OWN tables (sat.py's cmap,
    radar_mrms' palette) so the bar on the map edge cannot disagree with
    the pixels beside it. GeoColor ships no key -- there is no scale to
    read off a true-color picture."""
    key = GO._sandwich_colorbar()
    assert key and key["title"] == "°C" and key["img"]
    fr = [t[0] for t in key["ticks"]]
    assert fr == sorted(fr) and 0.0 <= fr[0] and fr[-1] <= 1.0
    rk = GO._radar_colorbar()
    assert rk and rk["title"] == "dBZ" and rk["ticks"]
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                       product="sandwich", frame_cache=str(tmp_path))
    assert out.get("key", {}).get("title") == "°C"
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                        product="geocolor", frame_cache=str(tmp_path))
    assert "key" not in out2


def test_the_loop_frames_follow_the_zoom(sm, anchored, tmp_path):
    """"its able to play blocky imagery which shouldn't happen." The back
    frames were world sheets only, so ▶ swapped a zoomed view's pyramid
    tiles for 6 px/deg the moment it ran. Each back bucket now carries a
    second, fine sheet over the focus box, pinned to the same minute,
    cached under its own satf_ name -- and a second ask builds nothing."""
    A = [-106.0, -66.0, 23.0, 39.0]
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                       focus=A, frame_cache=str(tmp_path))
    assert all(len(fr["sheets"]) == 2 for fr in out["frames"]), \
        "a back frame is missing its fine sheet"
    fine = out["frames"][0]["sheets"][1]
    assert fine["extent"] == A, "the fine sheet is not the focus box"
    satf = [f for f in os.listdir(str(tmp_path)) if f.startswith("satf_")]
    assert len(satf) == 2, satf
    n = len(sm.slider_calls)
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3, focus=A,
                 frame_cache=str(tmp_path))
    pinned = [c for c in sm.slider_calls[n:] if c[3] is not None]
    assert pinned == [], "a cached focus bucket was rebuilt"


def test_noaa_star_sharpens_the_us_ground(sm):
    """"can't you get the nice resolution sat imagery from NOAA and
    combine that with slider?" A window built finer than STAR_MIN_PPD
    lays STAR's CONUS frame over the SLIDER base inside its domain and
    keeps SLIDER everywhere else; the coarse world build never pays for
    the sharper feed at all."""
    box = [-120.0, -90.0, 25.0, 40.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(
        box, 60.0, birds=["goes-19"])
    assert sm.star_calls and sm.star_calls[0][0] == "goes-19"
    inside = _px(sheet, box, 60.0, -100.0, 30.0)
    outside = _px(sheet, box, 60.0, -115.0, 30.0)
    assert inside[2] > 150 and inside[0] > 150, \
        f"STAR never landed inside its domain: {inside}"
    assert outside[0] > 150 > outside[2], \
        f"the SLIDER base was lost outside the domain: {outside}"
    sm.star_calls.clear()
    world = [-180.0, 180.0, -85.0, 85.0]
    sheet2, _g2, _s2, _f2, _c2 = GO._imagery_mosaic(
        world, 2.0, birds=["goes-19"])
    assert sm.star_calls == [], "the world sheet paid for the 0.5 km feed"
    px2 = _px(sheet2, world, 2.0, -100.0, 30.0)
    assert px2[0] > 150 > px2[2]


def test_the_star_base_wears_the_sandwich_tint(sm):
    """Under the sandwich the sharper base is tinted through sector_map's
    own blend before it is pasted -- plain GeoColor inside a sandwich
    would read as a hole in the enhancement."""
    box = [-120.0, -90.0, 25.0, 40.0]
    sheet, _got, _st, _f, _cov = GO._imagery_mosaic(
        box, 60.0, birds=["goes-19"], product="fb_sandwich")
    assert sm.star_calls, "the sandwich skipped the sharper base"
    assert sm.blend_calls, "the STAR base skipped the tint"
    px = _px(sheet, box, 60.0, -100.0, 30.0)   # warm ground in the ramp
    assert px[2] > 150 and px[0] > 150, \
        f"the tinted STAR base was not kept where warm: {px}"


def test_star_ground_gates_the_deep_level(sm):
    """Level 4 exists only where the sharper feed does: the pyramid's
    ceiling is STAR's over its domain and SLIDER's everywhere else --
    including a PACUS-style domain unwrapped past the antimeridian."""
    assert GO._star_ground([-105.0, -95.0, 25.0, 35.0])
    assert not GO._star_ground([120.0, 140.0, -30.0, -10.0])
    sm._STAR_DOMAIN = [-184.4, -89.6, 14.0, 53.0]
    assert GO._star_ground([170.0, 179.0, 20.0, 40.0]), \
        "a domain past the antimeridian lost its own ground"
    assert GO._focus_level(10.0, GO.STAR_NATIVE_PPD) == 4
    assert GO._focus_level(10.0, GO.IMAGERY_NATIVE_PPD) == 3


def test_the_meteosats_ride_their_own_full_colour_view(sm):
    """No GeoColor exists for them, and no fit is honest here -- each bird is
    asked for its own day/night rendering through the cfg sector_map itself
    declares, so a layer rename upstream lands in one place."""
    GO._imagery_mosaic([-180.0, 180.0, -85.0, 85.0], 2.0,
                       birds=["meteosat-0deg"])
    assert sm.eumet_calls, "the Meteosat was never asked"
    sid, cfg = sm.eumet_calls[0]
    assert sid == "meteosat-0deg"
    assert cfg == _FakeSM._EUMETVIEW_LAYERS["meteosat-0deg"]


def test_imagery_mode_ships_opaque_full_colour_sheets(sm):
    """The wire says what the layer IS: `opaque` is what the viewer reads to
    draw the picture at 100%, and the PNG keeps its color -- a grey+alpha
    encode (the cloud sheet's trade) would throw the imagery away."""
    import base64
    import io
    from PIL import Image
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY)
    assert out["opaque"] is True
    assert out["mode"] == GO.SAT_MODE_IMAGERY
    assert out["label"] == "GeoColor imagery"
    assert out["valid"] == "2026-09-06 12:10 UTC"
    assert "fitted" not in out["source"]
    back = np.asarray(Image.open(io.BytesIO(
        base64.b64decode(out["sheets"][0]["img"]))).convert("RGBA"))
    px = back[170, 210]                    # lon -75, lat 0 at 2 px/deg
    assert px[0] > 150 > px[2], "the mosaic came back colorless"


def test_the_imagery_focus_sheet_asks_for_geocolors_own_ceiling(sm):
    """THE ZOOM BUG. Both readings were sized against SAT_NATIVE_PPD, which
    is band_13's full-disk pyramid (zoom 3, ~38 px/deg) -- so the imagery
    globe was held to the BAND's 2 km while GeoColor's own feed publishes a
    level deeper (zoom 4, ~76 px/deg, probed 2026-09-07). That ceiling is
    exactly what a reader hits when they scroll in and the picture stops
    improving. Each mode must ask against its own feed."""
    assert GO.IMAGERY_NATIVE_PPD > GO.SAT_NATIVE_PPD * 1.9
    box = [-115.0, -85.0, 28.0, 48.0]          # a 30-degree sector
    # The pyramid climbs to the level its own feed resolves and stops: the
    # imagery reaches a level the cloud veil is not allowed to.
    zi = GO._focus_level(30.0, GO.IMAGERY_NATIVE_PPD)
    zc = GO._focus_level(30.0, GO.SAT_NATIVE_PPD)
    assert zi > zc, "the imagery is held to the band's ceiling again"
    assert GO._focus_level_ppd(zi) > GO.SAT_NATIVE_PPD, \
        "the imagery's top level is no sharper than the band's"
    assert GO._focus_level_ppd(zi) <= GO.IMAGERY_NATIVE_PPD * 1.05, \
        "the pyramid asks the feed for detail it does not publish"
    # ...and the flow actually builds the focus at that level
    seen = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        seen.append(round(float(ppd), 1))
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        GO.satellite(ppd=6.0, mode=GO.SAT_MODE_IMAGERY, focus=box)
    assert seen[0] == 6.0, "the world sheet moved"
    assert set(seen[1:]) == {round(GO._focus_level_ppd(zi), 1)}, \
        f"the focus tiles were built at {set(seen[1:])} px/deg"


def test_the_slider_pyramid_depth_is_per_product():
    """Measured against the service, not assumed: GeoColor carries a level
    the bands do not. A table rather than a probe per fetch -- and _block
    steps DOWN on a total miss, which is what keeps a too-generous entry
    from ever blanking a map."""
    import sector_map as _SM
    assert _SM._SLIDER_MAX_ZOOM.get("geocolor") == 4
    assert _SM._SLIDER_MAX_ZOOM_DEFAULT == 3
    assert _SM._SLIDER_MAX_ZOOM.get("band_13",
                                    _SM._SLIDER_MAX_ZOOM_DEFAULT) == 3


def test_a_torn_slot_is_seen_on_the_picture_and_walked_back_from(sm):
    """The white wedge, finally run to ground. SLIDER writes a slot's
    tiles progressively; caught mid-publish, GeoColor carries a POLYGON of
    pure flat white (goes-18 20260907085022, measured: 21% of the window,
    with the clean slots either side at 0.0%). The cloud path's count
    guard never protected the imagery path, and the tile cache made "a
    torn frame is a ten-minute blemish" false -- a torn slot baked into a
    cached tile outlives its own healing upstream, which is why the wedge
    kept coming back (Evan: "the GOES has been doing that").

    So the picture path walks back exactly as the count path does, judged
    off the pixels: exactly-flat saturated regions, with genuinely black
    night ocean exempt or every quiet Pacific night would walk forever."""
    rng = np.random.default_rng(7)
    night = np.zeros((200, 300, 4), "uint8")
    night[..., :3] = rng.integers(0, 40, (200, 300, 3))
    night[..., 3] = 255
    assert GO._torn_picture(night) is False
    flat_black = night.copy()
    flat_black[40:120, 50:250, :3] = 0            # legit dark ocean
    assert GO._torn_picture(flat_black) is False, \
        "a quiet night ocean was called a tear"
    wedge = night.copy()
    wedge[40:120, 50:250, :3] = 255               # the artifact
    assert GO._torn_picture(wedge) is True
    stripe = night.copy()
    stripe[40:120, 50:250] = (255, 0, 0, 255)     # the red variant
    assert GO._torn_picture(stripe) is True
    overcast = night.copy()
    overcast[..., :3] = np.clip(rng.normal(230, 6, (200, 300, 3)),
                                0, 255).astype("uint8")
    assert GO._torn_picture(overcast) is False

    # ...and the mosaic WALKS: first slot torn, second clean, the clean
    # one is what lands
    torn_ts = {sm._SLOTS[0]}

    def _warp(sat_id, extent, out_w, out_h, max_tiles=12,
              product="geocolor", ts_override=None, sector="full_disk"):
        sm.slider_calls.append((sat_id, product, sector, ts_override))
        rgba = np.zeros((out_h, out_w, 4), dtype="uint8")
        if ts_override in torn_ts or ts_override is None:
            rgba[..., :3] = 255                   # the wedge fills the frame
        else:
            rgba[..., 0] = 200; rgba[..., 1] = 30; rgba[..., 2] = 30
        rgba[..., 3] = 255
        return rgba, str(ts_override or "latest")

    sm._slider_warp = _warp
    ext = [-180.0, 180.0, -85.0, 85.0]
    sheet, got, stamps, _f, _cov = GO._imagery_mosaic(
        ext, 2.0, birds=["goes-19"])
    assert "goes-19" in got
    px = _px(sheet, ext, 2.0, -75.0, 0.0)
    assert px[0] > 150 > px[2], "the torn slot's white frame was kept"
    walked = [c[3] for c in sm.slider_calls if c[0] == "goes-19"]
    assert sm._SLOTS[1] in walked, "the mosaic never walked back a slot"


def test_the_sandwich_drapes_the_globe_as_the_house_blend(sm, tmp_path):
    """"doing the sandwich would be cool for default." The globe reaches
    Evan's composite through the same _slider_warp router the sector map
    uses (product fb_sandwich), so the blend is HIS blend, not a likeness
    -- and each style keeps its own cache tag, or a GeoColor fallback tile
    would be handed to a Sandwich view and called cached."""
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                       product="sandwich", frame_cache=str(tmp_path))
    assert out["label"] == "Sandwich (Vis + IR)"
    assert out["product"] == "sandwich"
    assert out["opaque"] is True
    # the SLIDER birds were asked for the blend itself
    assert any(c[1] == "fb_sandwich" for c in sm.slider_calls), \
        "the sandwich never reached _slider_warp"
    # ...and its cache lives under its own tag, beside GeoColor's
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                 product="geocolor", frame_cache=str(tmp_path))
    import os
    tags = {f.split("_")[1] for f in os.listdir(str(tmp_path))
            if f.startswith("world_")}
    assert tags == {"img", "imgsw"}, tags
    # the resolver's full contract, in one place
    assert GO._imagery_resolve("geocolor")[3] == "img"
    assert GO._imagery_resolve("204")[1] == "sandwich"
    assert GO._imagery_resolve("sandwich")[0] == "fb_sandwich"


def test_a_style_change_makes_a_fresh_bundle_stale(panel, started, tmp_path,
                                                   monkeypatch):
    """The style is a fetch modifier like the loop: a young bundle wearing
    the OTHER imagery is stale however fresh its clock — "the sandwich was
    off when this was built" is not an answer to "show me the sandwich".
    And the default IS the sandwich, at Evan's word."""
    assert panel.product_wanted() == "sandwich", "the default moved"
    p = tmp_path / "satrad_overlay.json"
    p.write_text('{"sat": {"label": "x", "product": "geocolor"}}')
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    monkeypatch.setattr(panel, "_run_js", lambda js, cb=None:
                        (cb(None) if cb else None) or True)
    panel._ready = True
    panel._blob, panel._have = "", ()
    try:
        panel._tick()          # adopts the geocolor bundle...
        assert panel._product_have == "geocolor"
        assert _view_fetches(started), \
            "a bundle wearing the wrong imagery was accepted as fresh"
        argv = _view_fetches(started)[-1]
        assert argv[argv.index("--sat-product") + 1] == "sandwich"
    finally:
        panel._ready = False
        panel._proc = None
        panel._stop_prewarm()
        panel._blob, panel._have, panel._stamp = "", (), None
        panel._product_have = ""


def test_cloud_mode_is_untouched_by_the_new_flag():
    """The mesoanalysis globe's layer must not grow an opaque switch it
    never asked for -- its bundle stays exactly what it was."""
    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None):
        w, h = GO._sheet_size(extent, ppd)
        return (np.zeros((h, w, 4), "uint8"), ["goes-19"], ["00:00 UTC"],
                {}, np.ones((h, w), "float32"))

    with mock.patch.object(GO, "_cloud_mosaic", _mosaic):
        out = GO.satellite()
    assert out["label"] == "Cloud tops (IR window)"
    assert "opaque" not in out and "mode" not in out


def test_a_pan_rebuilds_only_the_focus_sheet(sm, anchored, tmp_path):
    """THE "IT NEVER SHARPENS" BUG, builder half. Measured on the live
    feeds: the world mosaic is 26 s of a 46 s imagery pass and the focus
    sheet is the other 20 -- and a moved view invalidates only the focus.
    Rebuilding both on every pan meant the fetch could rarely finish before
    the reader moved again and restarted it, so the world sheet was all
    that ever reached the map (radar looked fine throughout, because its
    mosaics ship whole at their own resolution either way).

    Cached per ten-minute scan bucket -- the cadence the birds publish at
    -- so a pan pays for the half that actually changed."""
    seen = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        seen.append(round(abs(extent[1] - extent[0])))
        return real(extent, ppd, **kw)

    A = [-106.0, -66.0, 23.0, 39.0]
    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        one = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=A,
                           frame_cache=str(tmp_path))
        n_cold = len(seen)
        # THE SAME VIEW AGAIN: the world sheet is cached per scan bucket
        # and every focus tile is cached under its own place on the
        # lattice, so a second look costs nothing at all.
        two = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=A,
                           frame_cache=str(tmp_path))
    assert n_cold > 1, "a cold pass should build the world and the focus"
    assert seen[n_cold:] == [], \
        f"looking at the same view again rebuilt {seen[n_cold:]}"
    assert two["sheets"] == one["sheets"], \
        "the reused sheets came back different"
    # ...and a PAN pays only for the ground it newly exposed. The lattice
    # is fixed, so the tiles it still covers are the tiles it already has —
    # which is the whole reason SLIDER feels instant and a bespoke
    # per-view sheet never could.
    world = round(abs(GO.WORLD_EXTENT[1] - GO.WORLD_EXTENT[0]))
    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        del seen[:]
        GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                     focus=[-100.0, -60.0, 23.0, 39.0],
                     frame_cache=str(tmp_path))
    assert world not in seen, "the pan paid for the world mosaic again"
    assert len(seen) < n_cold - 1, \
        f"the pan rebuilt {len(seen)} tiles against a cold {n_cold - 1}"


def test_a_cold_coarse_stage_ships_nothing_rather_than_a_dead_sky(sm,
                                                                  anchored,
                                                                  tmp_path):
    """THE "ABSOLUTELY NOTHING" REGRESSION. On a cold cache the coarse
    stage used to come back {"sat": null}, get written over the real
    bundle on disk, and get pushed -- which blanked the pane on the spot
    and poisoned what the next boot adopts (Evan: "there's absolutely
    nothing when you first open the app... you went backwards"). A
    cache-only pass that finds nothing must say NOTHING: the sat key is
    omitted, never null, and radar and hazards are never built at all --
    the first cut still ran the full radar build inside the stage whose
    entire point was to be instant."""
    calls = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        calls.append(extent)
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _spy), \
         mock.patch.object(GO, "radar",
                           side_effect=AssertionError(
                               "the instant stage built radar")), \
         mock.patch.object(GO, "nws",
                           side_effect=AssertionError(
                               "the instant stage built hazards")):
        out = GO.bundle(want=("sat", "radar", "nws"), sat_mode="imagery",
                        focus=[-100.0, -80.0, 25.0, 40.0],
                        frame_cache=str(tmp_path), focus_cached_only=True)
    assert calls == [], "a cache-only pass fetched imagery"
    assert "sat" not in out, "a dead sat layer was shipped as null"
    assert "radar" not in out and "nws" not in out


def test_the_coarse_stage_merges_over_the_page_not_over_the_radar(gui,
                                                                  tmp_path):
    """The coarse bundle is partial by design (satellite only), so the
    panel merges it over what the page already holds -- pushed alone
    mid-session it would blank the radar and hazards for the seconds
    until the fine bundle lands."""
    import frostbyte_gui as G
    p = G.SatRadGlobePanel.__new__(G.SatRadGlobePanel)
    pushed = []
    p._run_js = lambda js, cb=None: pushed.append(js) or True
    p._stamp = None
    p._frames_have = 1
    old = {"built": "x", "sat": {"label": "old sky", "sheets": []},
           "radar": {"label": "echoes", "sheets": []}}
    p._blob = json.dumps(old, separators=(",", ":")).replace("</", "<\\/")
    coarse = tmp_path / "b.json.coarse"
    coarse.write_text(json.dumps(
        {"built": "y", "sat": {"label": "cached sky", "sheets": []}}))
    assert p._adopt_stage(str(coarse), ("sat", "radar"), None, 1) is True
    merged = json.loads(p._blob.replace("<\\/", "</"))
    assert merged["sat"]["label"] == "cached sky", "the coarse sat lost"
    assert merged["radar"]["label"] == "echoes", \
        "the merge dropped the radar the page was showing"
    # ...and a coarse file with no real sat is refused outright
    dead = tmp_path / "dead.coarse"
    dead.write_text(json.dumps({"built": "z", "sat": None}))
    assert p._adopt_stage(str(dead), ("sat",), None, 1) is False


def test_an_all_dead_stored_bundle_is_not_adopted(panel, tmp_path,
                                                  monkeypatch):
    """Healing for a file the buggy build may have left behind: a bundle
    whose every layer is null paints nothing, and adopting it convinces
    the pane it has already answered."""
    p = tmp_path / "satrad_overlay.json"
    p.write_text(json.dumps({"built": "x", "sat": None, "radar": None}))
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    panel._blob, panel._have = "", ()
    panel._adopt(str(p))
    assert panel._blob == "", "an all-dead bundle was adopted"


def test_the_splash_can_hold_for_the_first_sky(panel):
    """"why can't the splash screen just load for a minute" -- it can:
    sky_ready is what boot.wait polls, true only once a bundle with real
    satellite content has been PUSHED, and boot_fetch is the one-shot
    that lets the first fetch run even though the layout pass has put the
    session's saved tab back and the pane is hidden."""
    panel._stamp = None
    panel._blob = ""
    assert panel.sky_ready() is False
    panel._blob = '{"built":"x","radar":{"label":"r"}}'
    panel._stamp = 1
    assert panel.sky_ready() is False, "radar alone counted as a sky"
    panel._blob = '{"built":"x","sat":{"label":"s"}}'
    assert panel.sky_ready() is True
    panel._stamp = None
    assert panel.sky_ready() is False, "an unpushed bundle counted"
    try:
        panel.boot_fetch()
        assert panel._aim_hot or panel._proc is not None, \
            "boot_fetch did not arm a hidden-pane fetch"
    finally:
        panel._aim_hot = False
        panel._proc = None
        panel._blob, panel._stamp = "", None


def test_the_coarse_stage_falls_back_down_the_pyramid(sm, anchored, tmp_path):
    """SLIDER's translateTileNumber, which shows a COARSER level rather
    than nothing while the finer tiles are still arriving. Zooming in is
    the case that matters: the level just asked for is empty by
    definition, and the wider view the reader came from is sitting in the
    cache a level or two down. Asking only about the target level found
    nothing every time and shipped the 6 px/deg world sheet alone.

    Measured live after this: a zoom put 34 px/deg on screen in 0.1 s and
    the 68 px/deg tiles landed behind it."""
    wide = [-140.0, -60.0, 10.0, 50.0]
    tight = [-100.0, -72.0, 26.0, 42.0]

    def spans(out):
        return {round(abs(s["extent"][1] - s["extent"][0]), 3)
                for s in out["sheets"]
                if abs(s["extent"][1] - s["extent"][0]) < 300}

    # The wide view builds a level and caches it. Which level is the
    # pyramid's business -- the span asks for one and the tile budget can
    # step it down -- so this reads the answer off the tiles rather than
    # recomputing it, and cares only that the tight view wants a finer one.
    wide_out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=wide,
                            frame_cache=str(tmp_path))
    tight_out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=tight,
                             frame_cache=str(tmp_path))
    wide_span, tight_span = spans(wide_out), spans(tight_out)
    assert wide_span and tight_span
    assert min(wide_span) > max(tight_span), \
        "the two views built the same level; there is no fallback to test"

    # Now the FALLBACK, on ground whose fine tiles are not cached: a tight
    # view next door, asked for the first stage only. It must serve the
    # coarser level it does have, and fetch nothing at all.
    # Inside the wide view's coarse tiles, but sharing none of the tight
    # view's fine ones -- otherwise the fallback finds the fine level
    # already cached (which is right, and not what this is testing).
    nextdoor = [-145.0, -120.0, 20.0, 35.0]
    calls = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        calls.append(round(float(ppd), 1))
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                           focus=nextdoor, frame_cache=str(tmp_path),
                           focus_cached_only=True)
    assert calls == [], f"the coarse stage fetched {calls}"
    got = spans(out)
    assert got, "the coarse stage shipped the world sheet alone"
    assert got <= wide_span, \
        f"the fallback served {got}, not the coarser level it had cached"


def test_the_warm_fills_outward_from_the_opening_bird(sm, anchored,
                                                      tmp_path):
    """"can you focus on loading just the satellite that comes up at
    first?" The session opens on one bird's ground, so within each level
    the tiles nearest its disk centre build first and the far side of the
    planet builds last — a warm cut short (or still running when the pane
    opens) has then sharpened what the reader is actually facing, instead
    of walking the lattice Greenwich-first."""
    seen = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        seen.append(list(extent))
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        GO.prewarm(levels=1, cache_dir=str(tmp_path),
                   first=(-75.2, 0.0))
    # seen[0] is the world pass; the rest are level-1 tiles in build order
    tiles = seen[1:]
    assert len(tiles) > 4, "the warm built too little to order"

    def dist(ext):
        clon = (ext[0] + ext[1]) / 2.0
        return abs(((clon + 75.2 + 180.0) % 360.0) - 180.0)

    near_half = [dist(t) for t in tiles[:len(tiles) // 2]]
    far_half = [dist(t) for t in tiles[len(tiles) // 2:]]
    assert max(near_half) <= min(far_half) + 60.0, \
        "the warm is not filling outward from the opening bird"
    assert dist(tiles[0]) < 45.0, \
        f"the first tile built was {dist(tiles[0]):.0f}° from the bird"


def test_warmed_ground_stays_sharp_after_the_bucket_rolls(sm, tmp_path,
                                                          monkeypatch):
    """"i said the ENTIRE GLOBE." Making the whole planet sharp is only
    possible if a tile outlives the ten-minute scan it was built for --
    otherwise "sharp everywhere" would mean rebuilding the entire globe
    every ten minutes, which cannot be done and is not what anybody wants:
    browsing the South Atlantic needs the imagery to be THERE and to say
    when it is from, not to be the current scan.

    So the fallback stage reads the newest tile at each place whatever
    bucket it came from -- and the world sheet under it the same way, or
    the "instant" stage would spend half a minute rebuilding five birds'
    worth of planet because the clock ticked."""
    at = [datetime(2026, 9, 7, 6, 0)]
    monkeypatch.setattr(GO, "_loop_anchor", lambda: at[0])
    box = [-120.0, -60.0, -50.0, -20.0]
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=box,
                 frame_cache=str(tmp_path))
    # ...the scan bucket rolls twice, and nothing is rebuilt for it
    at[0] = datetime(2026, 9, 7, 6, 20)
    calls = []
    real = GO._imagery_mosaic

    def _spy(extent, ppd, **kw):
        calls.append(round(float(ppd), 1))
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _spy):
        out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, focus=box,
                           frame_cache=str(tmp_path),
                           focus_cached_only=True)
    assert calls == [], f"the fallback stage rebuilt {calls} after a roll"
    assert out is not None, "the fallback stage lost the world sheet"
    fine = [s for s in out["sheets"]
            if abs(s["extent"][1] - s["extent"][0]) < 300]
    assert fine, "warmed ground went blank when its bucket rolled"


def test_superseded_tiles_are_pruned_by_place_not_by_age(tmp_path):
    """What bounds a globe-wide warm to one globe's worth of disk. Once a
    newer tile lands at the same place on the lattice the older file can
    never be read again -- _tile_newest takes the newest -- so it goes,
    however young it is. Pruning by age alone would keep a hundred tiles
    every ten minutes for as long as the cap allowed."""
    box = GO._focus_tile_box(1, 2, 1)
    ppd = GO._focus_level_ppd(1)
    for bucket in ("202609070600", "202609070610", "202609070620"):
        GO._frame_cache_write(
            str(tmp_path), "tile_img_1_2_1_" + bucket, box, ppd,
            {"valid": bucket,
             "sheets": [{"img": "AA", "valid": bucket, "source": "x",
                         "extent": [round(v, 4) for v in box]}]})
    # a DIFFERENT place, which must survive untouched
    other = GO._focus_tile_box(1, 3, 1)
    GO._frame_cache_write(str(tmp_path), "tile_img_1_3_1_202609070600",
                          other, ppd,
                          {"valid": "x", "sheets": [
                              {"img": "AA", "valid": "x", "source": "x",
                               "extent": [round(v, 4) for v in other]}]})
    assert GO._tile_newest(str(tmp_path), "img", 1, 2, 1, box,
                           ppd)["valid"] == "202609070620"
    GO._frame_cache_prune(str(tmp_path))
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["tile_img_1_2_1_202609070620.json",
                    "tile_img_1_3_1_202609070600.json"], left
    assert GO._tile_newest(str(tmp_path), "img", 1, 2, 1, box, ppd) is not None


def test_a_cached_world_still_guards_the_focus_sheet(sm, anchored, tmp_path):
    """The guard compares the fine sheet's coverage against the WORLD's, so
    a cached world has to carry its coverage or the guard silently stops
    guarding — and a focus sheet missing a bird would be drawn as clear
    sky over the ground someone zoomed in to read."""
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frame_cache=str(tmp_path))
    real = GO._imagery_mosaic

    def _half(extent, ppd, **kw):
        sheet, got, stamps, fits, cov = real(extent, ppd, **kw)
        cov = cov.copy()
        cov[:, cov.shape[1] // 2:] = 0.0          # a bird went missing
        return sheet, got, stamps, fits, cov

    with mock.patch.object(GO, "_imagery_mosaic", _half):
        out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                           focus=[-106.0, -66.0, 23.0, 39.0],
                           frame_cache=str(tmp_path))
    assert len(out["sheets"]) == 1, \
        "a half-blind focus tile was shipped over a cached world"


def test_an_imagery_fine_sheet_missing_a_bird_is_still_dropped(sm):
    """The coverage guard is the flow's, not the cloud mosaic's: a fine
    imagery sheet that lost a bird would read as bare ground at exactly the
    zoom someone went there to look, so it is dropped the same way."""
    calls = []
    real = GO._imagery_mosaic

    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None,
                product=GO.IMAGERY_PRODUCT):
        got = real(extent, ppd, max_tiles=max_tiles, birds=birds,
                   fits=fits, product=product)
        # Keyed on the EXTENT rather than on call order: the focus tiles
        # are built in parallel now, so "the second call" is not a thing
        # that exists.
        world = abs(extent[1] - extent[0]) > 300
        calls.append(world)
        if not world:                   # a focus tile: half the ground
            sheet, birds_got, stamps, fits2, cov = got
            cov = cov.copy()
            cov[:, cov.shape[1] // 2:] = 0.0
            return sheet, birds_got, stamps, fits2, cov
        return got

    with mock.patch.object(GO, "_imagery_mosaic", _mosaic):
        out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                           focus=[-100, -80, 30, 45])
    assert calls.count(False) >= 1, "the focus pass never ran"
    assert len(out["sheets"]) == 1, "a half-blind fine tile was shipped"


def test_the_bundle_carries_the_sat_mode_through():
    seen = {}

    def _sat(extent, product=None, ppd=None, focus=None, mode=None, **kw):
        seen["mode"] = mode
        return {"label": "x", "sheets": [], "valid": "", "source": "",
                "birds": []}

    with mock.patch.object(GO, "satellite", _sat):
        GO.bundle(want=("sat",), sat_mode=GO.SAT_MODE_IMAGERY)
    assert seen["mode"] == GO.SAT_MODE_IMAGERY


def test_the_cli_speaks_imagery(tmp_path):
    """The panel fetches through the CLI, so --sat-mode has to reach
    bundle() -- and the default stays cloud, because the meso launcher's
    argv predates the flag."""
    seen = {}

    def _bundle(extent=None, want=(), sat_product=None, sat_ppd=None,
                radar_ppd=None, focus=None, sat_mode=None, **kw):
        seen["mode"] = sat_mode
        seen["frames"] = kw.get("frames")
        return {"built": "2026-09-06T00:00:00Z"}

    out = tmp_path / "b.json"
    with mock.patch.object(GO, "bundle", _bundle):
        GO.main([str(out), "--want", "sat", "--sat-mode", "imagery"])
        assert seen["mode"] == GO.SAT_MODE_IMAGERY
        GO.main([str(out), "--want", "sat"])
        assert seen["mode"] == GO.SAT_MODE_CLOUD


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------
@pytest.fixture
def anchored(monkeypatch):
    """The loop measured from a PINNED noon: bucket arithmetic must not
    depend on when the test happens to run."""
    monkeypatch.setattr(GO, "_loop_anchor",
                        lambda: datetime(2026, 9, 6, 12, 0))


def test_a_loop_bundle_pins_each_bird_to_its_buckets_slot(sm, anchored,
                                                          tmp_path):
    """frames=3 is two BACK buckets (11:40, 11:50) plus the live sheets.
    Each SLIDER bird takes its own newest slot at or before the bucket and
    each Meteosat its floored scan -- one minute of sky per frame, not
    "whatever was newest while the frame happened to build". Oldest first,
    so the viewer plays forward."""
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                       frame_cache=str(tmp_path))
    assert len(out["frames"]) == 2
    v0, v1 = out["frames"][0]["valid"], out["frames"][1]["valid"]
    assert v0 < v1 <= out["valid"], "the frames do not play forward"
    # order-insensitive: the frames BUILD newest-first now (the long
    # loop's budget rule) while the wire stays oldest-first
    pinned = [c[3] for c in sm.slider_calls if c[3] is not None]
    assert sorted(pinned) == [20260906114000, 20260906115000], \
        "a bucket took a slot from the wrong minute"
    assert sorted(t.minute for t in sm.frame_asks) == [40, 50], \
        "the Meteosat frames were not floored to the buckets"
    # each back frame is one world sheet; the live frame keeps its own shape
    assert all(len(fr["sheets"]) == 1 for fr in out["frames"])


def test_loop_buckets_are_cached_and_validated(sm, anchored, tmp_path):
    """A bucket in the past never changes, so the second build fetches
    NOTHING for the back frames -- and a cache written for one ppd answers
    no question about another."""
    GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                 frame_cache=str(tmp_path))
    n = len(sm.slider_calls)
    out2 = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                        frame_cache=str(tmp_path))
    fresh = [c for c in sm.slider_calls[n:] if c[3] is not None]
    assert fresh == [], "a cached bucket was rebuilt"
    assert len(out2["frames"]) == 2
    n = len(sm.slider_calls)
    GO.satellite(ppd=1.0, mode=GO.SAT_MODE_IMAGERY, frames=3,
                 frame_cache=str(tmp_path))
    fresh = [c for c in sm.slider_calls[n:] if c[3] is not None]
    assert len(fresh) == 2, "a cache built at 2 ppd answered a 1 ppd ask"


def test_the_radar_loop_time_matches_the_same_buckets(anchored, monkeypatch,
                                                      tmp_path):
    """Frame -2's echoes and frame -2's cloud must be the same minute of
    sky: the worldwide composite takes the manifest frame nearest each
    bucket, and the MRMS half is asked for the bucket times themselves."""
    import calendar
    epochs = {}
    for mm in (30, 40, 50, 0):
        t = datetime(2026, 9, 6, 12 if mm == 0 else 11, mm)
        epochs[mm] = calendar.timegm(t.timetuple())
    past = [{"time": epochs[mm] + 120, "path": "/p%d" % mm}
            for mm in (30, 40, 50, 0)]      # two minutes off each bucket

    class _RW:
        @staticmethod
        def fetch_manifest():
            return {"host": "h", "radar": {"past": past}}

    picked, mrms_when = [], []

    def _rv(extent, ppd, pick=None):
        if pick is not None:
            picked.append(pick[1]["time"])
        arr = np.zeros((8, 8, 4), dtype="uint8")
        arr[..., 0] = 253
        arr[..., 3] = 255
        return arr, [-100, -90, 30, 40], "ts"

    def _mrms_frames(extent, when, ppd):
        mrms_when.append(when)
        return []

    monkeypatch.setitem(sys.modules, "radar_world", _RW)
    monkeypatch.setattr(GO, "_rainviewer_sheet", _rv)
    monkeypatch.setattr(GO, "_mrms_frame_sheets", _mrms_frames)
    monkeypatch.setattr(GO, "_mrms_sheets", lambda *a, **k: [])
    out = GO.radar(frames=3, frame_cache=str(tmp_path))
    assert len(out["frames"]) == 2
    # SORTED, both: the buckets are built FRAME_WORKERS abreast, so the order
    # they reach these stubs in is whichever thread wins. Asserted as a list,
    # this failed twice on a loaded two-core runner ([50, 40]) and never on a
    # desk. What is being checked is the pairing, not the race.
    assert sorted(picked) == [epochs[40] + 120, epochs[50] + 120], \
        "a bucket took the wrong worldwide frame"
    assert sorted(w.minute for w in mrms_when) == [40, 50]


def test_an_mrms_file_too_far_from_its_bucket_is_left_out(monkeypatch):
    """Past MRMS_FRAME_SLACK_S the file describes a different sky, and
    RainViewer's estimate underneath is the honest answer for that
    minute."""
    from datetime import timezone as _tz

    class _RM:
        MRMS_DOMAIN_BOUNDS = ((None, (-130.0, -60.0, 20.0, 55.0)),)
        DEFAULT_PRODUCT = "MergedReflectivityQCComposite"

        @staticmethod
        def nearest_mrms_url(product, when, domain):
            return "http://x/f.gz", "f.gz"

        @staticmethod
        def _parse_valid_time(name):
            return datetime(2026, 9, 6, 10, 0, tzinfo=_tz.utc)  # 100 min off

        @staticmethod
        def download_and_unzip(url):
            raise AssertionError("a stale file was still downloaded")

        @staticmethod
        def panel_frame_grid(path, box, **kw):
            raise AssertionError("a stale file was still decoded")

    monkeypatch.setitem(sys.modules, "radar_mrms", _RM)
    got = GO._mrms_frame_sheets([-180, 180, -85, 85],
                                datetime(2026, 9, 6, 11, 40))
    assert got == []


# ---------------------------------------------------------------------------
# The page builder
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def satpage(tmp_path_factory):
    return fb_sat_globe.emit(str(tmp_path_factory.mktemp("srg")))


def test_the_page_is_chrome_and_carries_no_weather(satpage):
    """Rule 2. The page frames the planet with nothing on it -- no tiles,
    the bare-relief flag up -- because everything live arrives on the
    overlay wire. A page that baked imagery in would go stale in ten
    minutes and cost a 17 MB rebuild to freshen."""
    with open(satpage, encoding="utf-8") as fh:
        html = fh.read()
    i = html.index('<script type="application/json" id="fb-data">')
    j = html.index("</script>", i)
    data = json.loads(html[i:j].split(">", 1)[1])
    assert data["tiles"] == []
    assert data["meta"]["bare_relief"] is True
    assert data["meta"]["title"] == "Satellite & Radar — Live"
    assert "sat" not in data and "overlays" not in data
    # baked self-contained like every globe: the coast net is in the page,
    # not a placeholder waiting for one
    assert "var COAST" in html and "__FB_COAST_JS__" not in html


# ---------------------------------------------------------------------------
# The viewer, censused under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


IMG_BUNDLE = {
    "built": "2026-09-06T12:10:00Z",
    "sat": {"label": "GeoColor imagery", "valid": "12:10 UTC",
            "source": "CIRA SLIDER", "mode": "imagery", "opaque": True,
            "birds": ["goes-19"],
            "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                        "valid": "12:10 UTC", "source": "world"}]},
    "radar": {"label": "Base reflectivity", "valid": "12:12 UTC",
              "source": "MRMS",
              "sheets": [{"img": "BBBB", "extent": [-180, 180, -85, 85],
                          "valid": "12:12 UTC", "source": "RainViewer"}]},
}


def _loop_bundle():
    """IMG_BUNDLE plus two satellite back frames on a DISTINCTIVE extent,
    so a test can tell whose sheet is on the map by asking
    FB_OVERLAY_SHEETS rather than reading pixels the stub never decodes."""
    b = json.loads(json.dumps(IMG_BUNDLE))
    b["sat"]["frames"] = [
        {"valid": "11:40 UTC",
         "sheets": [{"img": "DDDD", "extent": [-180, 180, -80, 80],
                     "valid": "11:40 UTC", "source": "w"}]},
        {"valid": "11:50 UTC",
         "sheets": [{"img": "EEEE", "extent": [-180, 180, -80, 80],
                     "valid": "11:50 UTC", "source": "w"}]},
    ]
    return b


def _run(page, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 1440; this.height = 680;
      Object.defineProperty(this, 'src', {set: function () {
        if (self.onload) self.onload();
      }});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const BUNDLE = %s;
    const LOOPB = %s;
    function rack() {
      var m = r.el('lay').innerHTML.match(/data-k="([a-z]+)"/g) || [];
      return m.map(x => x.slice(8, -1));
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           json.dumps(IMG_BUNDLE), json.dumps(_loop_bundle()), script)
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_bare_page_opens_as_a_globe_and_takes_the_bundle(satpage):
    """A payload with no tiles frames the PLANET (the viewer's own
    tile-less rule), so the page opens orthographic -- and the live bundle
    installs into it exactly as it does over an analysis."""
    got = _run(satpage, """
      const mode = r.window.FB_BENCH(1).mode;
      const state = r.window.FB_OVERLAY(BUNDLE);
      const dead = (r.el('lay').innerHTML.match(
          /class="dead"[^>]*data-k="([a-z]+)"/g) || [])
          .map(x => x.match(/data-k="([a-z]+)"/)[1]);
      console.log(JSON.stringify({mode: mode, state: state,
                                  rows: rack(), dead: dead}));
    """)
    assert got["mode"] == "ortho"
    assert got["state"]["sat"] == "12:10 UTC"
    assert got["state"]["radar"] == "12:12 UTC"
    assert "sat" in got["rows"] and "radar" in got["rows"]
    # the sheets-shaped bundle is the modern wire; keying the radar row on
    # the legacy single-picture `.img` gave every LIVE bundle a dead
    # disabled row -- echoes on the map the rack refused to switch off
    assert "radar" not in got["dead"], "a live radar bundle drew a dead row"


def test_an_opaque_layer_composites_at_full_alpha(satpage):
    """Rule 1's viewer half. The bundle says the imagery IS the product,
    and the viewer believes it: 1.0 where the cloud veil draws at the house
    0.85 -- and only for the layer that said so."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      const opaque = {sat: r.window.FB_OV_ALPHA('sat'),
                      radar: r.window.FB_OV_ALPHA('radar')};
      const veil = BUNDLE.sat;
      delete veil.opaque; delete veil.mode;
      r.window.FB_OVERLAY(BUNDLE);
      const cloud = {sat: r.window.FB_OV_ALPHA('sat')};
      console.log(JSON.stringify({opaque: opaque, cloud: cloud}));
    """)
    assert got["opaque"]["sat"] == 1
    assert got["opaque"]["radar"] == 0.92, "opacity leaked across layers"
    assert got["cloud"]["sat"] == 0.85


def test_fb_aim_flies_the_sphere_to_the_box(satpage):
    """The launcher's voice when a sector is picked: the globe turns to
    face the box and stands closer, and it is STILL the globe -- aim must
    not be a back door into the flat view the wheel already refused."""
    got = _run(satpage, """
      const before = r.window.FB_VIEW();
      const aimed = r.window.FB_AIM(-105, -95, 30, 40);
      const view = r.window.FB_VIEW();
      const bad = r.window.FB_AIM('x', 0, 0, 0);
      console.log(JSON.stringify({before: before, aimed: aimed,
                                  view: view, bad: bad}));
    """)
    assert got["aimed"]["mode"] == "ortho"
    assert got["aimed"]["span"] < got["before"]["span"], "aim did not zoom"
    cx = (got["view"]["lon0"] + got["view"]["lon1"]) / 2
    cy = (got["view"]["lat0"] + got["view"]["lat1"]) / 2
    assert abs(cx - -100) < 2 and abs(cy - 35) < 2, "aim missed the box"
    assert got["bad"] is None, "a malformed box moved the camera"


def test_the_animation_bar_rides_the_imagery_globe(satpage):
    """NEXLAB's bottom strip, on the imagery globe only: it appears with
    an opaque satellite bundle, names the product and its valid time in
    the top line, and offers ▶ as the way INTO a loop -- with no frames
    on the wire the press is held for the panel (FB_TAKE_PLAY drains it
    exactly once) and the loop layer arms so the frames play the moment
    they land. A cloud-mode bundle never shows the bar."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(BUNDLE);
      const bar = r.el('animbar'), out = {};
      out.shown = bar.style.display;
      out.top = r.el('animtop').textContent;
      out.hint = r.el('animhint').textContent;
      out.count = r.el('animcount').textContent;
      r.el('animplay').click();
      out.play1 = r.window.FB_TAKE_PLAY();
      out.play2 = r.window.FB_TAKE_PLAY();
      out.loopOn = !!r.window.FB_LAYER().loop;
      r.window.FB_OVERLAY({built: '', sat: {label: 'Cloud tops',
        valid: '12:10 UTC', sheets: [{img: 'AAAA',
        extent: [-180, 180, -85, 85]}]}});
      out.cloud = bar.style.display;
      console.log(JSON.stringify(out));
    """)
    assert got["shown"] == "block", "the bar never appeared"
    assert "GEOCOLOR IMAGERY" in got["top"] and "VALID" in got["top"]
    assert "▶" in got["hint"], got["hint"]
    assert got["count"] == "live"
    assert got["play1"] is True and got["play2"] is False, \
        "FB_TAKE_PLAY must hand the ask over exactly once"
    assert got["loopOn"] is True, "▶ did not arm the loop layer"
    assert got["cloud"] == "none", "a cloud-mode page wore the scrubber"


def test_the_bar_scrubs_and_parks_the_loop(satpage):
    """Scrubbing is reading, not playing: a stepper press parks the loop
    on a frame -- the timer stops, ▶ shows as playable again, the counter
    names the parked frame, and the sheets on the map are that frame's.
    ▶ from a parked frame resumes the clock."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(LOOPB);
      r.window.FB_LAYER('loop', true);   // arms and shows frame 0
      r.el('animback').click();          // parks: 0 -> wraps to live
      r.el('animback').click();          // live -> back frame 1
      const out = {};
      out.count = r.el('animcount').textContent;
      out.glyph = r.el('animplay').textContent;
      out.ext = r.window.FB_OVERLAY_SHEETS().sat.map(
          s => s.extent[3]);
      r.el('animplay').click();          // resume
      out.glyph2 = r.el('animplay').textContent;
      console.log(JSON.stringify(out));
    """)
    assert got["count"] == "2/3", got
    assert got["glyph"] == "▶", "a parked loop still claims to be playing"
    assert 80 in got["ext"] and 85 not in got["ext"], \
        "the parked frame's sheets are not the ones on the map"
    assert got["glyph2"] == "❚❚", "▶ did not resume the parked loop"


def test_a_long_loops_tail_streams_in_through_frames_more(satpage):
    """FB_FRAMES_MORE prepends older cached frames in front of what is
    playing -- the long loop's delivery road -- deduped by stamp so a
    re-stream after a reload doubles nothing, and the counter grows."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(LOOPB);
      const older = [{valid: '11:20 UTC',
                      sheets: [{img: 'FFFF', extent: [-180, 180, -80, 80],
                                valid: '11:20 UTC', source: 'w'}]}];
      const out = {};
      out.n1 = r.window.FB_FRAMES_MORE('sat', older);
      out.n2 = r.window.FB_FRAMES_MORE('sat', older);
      out.first = ((r.window.FB_OVERLAY(LOOPB), null),
                   null);   // a fresh bundle replaces the frame list
      out.reset = (LOOPB.sat.frames || []).length;
      console.log(JSON.stringify(out));
    """)
    assert got["n1"] == 3, "the older frame never joined the loop"
    assert got["n2"] == 3, "a re-stream doubled a frame"


def test_the_colorbars_and_watermark_ride_the_canvas(satpage):
    """A layer that ships a `key` wears it on the canvas -- so a saved
    PNG keeps the scale -- and the imagery page signs its corner with the
    translucent FrostByte mark, COD's arrangement in the suite's hand."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      var b = JSON.parse(JSON.stringify(BUNDLE));
      b.sat.key = {img: 'CCCC', ticks: [[0, '-100'], [1, '-20']],
                   title: '\\u00b0C'};
      r.window.FB_OVERLAY(b);
      const texts = r.ops('cv').filter(o => o.op === 'fillText')
                     .map(o => String(o.args[0]));
      console.log(JSON.stringify({texts: texts}));
    """)
    texts = got["texts"]
    assert any("FrostByte" in t for t in texts), "the watermark is missing"
    assert "-100" in texts and "-20" in texts, "the key's ticks never drew"
    # the ramp lies along the BOTTOM since 2026-09-22, over the radar
    # ladder, and a bar down there says what it is in full
    assert any("Cloud-Top Temperature" in t and "°C" in t for t in texts), (
        "the key's title never drew")


def test_the_loop_plays_the_back_frames_and_the_stamp_follows(satpage):
    """▶ opens on the OLDEST frame and plays forward; the sheets on the map
    are the frame's, the key line swears to the frame's own time, and a
    layer with no frames of its own keeps drawing its live sheets rather
    than dropping off mid-loop. Off restores the live sky exactly."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      const rows0 = rack();
      r.window.FB_OVERLAY(LOOPB);
      const rows1 = rack();
      r.window.FB_LAYER('sat', true); r.window.FB_LAYER('radar', true);
      const liveEx = r.window.FB_OVERLAY_SHEETS().sat[0].extent;
      r.window.FB_LAYER('loop', true);
      const f0 = {sat: r.window.FB_OVERLAY_SHEETS().sat[0].extent,
                  radar: r.window.FB_OVERLAY_SHEETS().radar.length,
                  stamp: r.el('keys').innerHTML.indexOf('11:40') >= 0,
                  live: r.el('keys').innerHTML.indexOf('12:10') >= 0};
      r.window.FB_LAYER('loop', false);
      const off = {sat: r.window.FB_OVERLAY_SHEETS().sat[0].extent,
                   stamp: r.el('keys').innerHTML.indexOf('12:10') >= 0};
      console.log(JSON.stringify({rows0: rows0, rows1: rows1,
                                  liveEx: liveEx, f0: f0, off: off}));
    """)
    assert "loop" not in got["rows0"], "a frameless bundle grew a loop row"
    assert "loop" in got["rows1"]
    assert got["liveEx"] == [-180, 180, -85, 85]
    assert got["f0"]["sat"] == [-180, 180, -80, 80], \
        "the loop did not open on the oldest frame"
    assert got["f0"]["radar"] == 1, \
        "the frameless radar dropped off the map mid-loop"
    assert got["f0"]["stamp"] and not got["f0"]["live"], \
        "the key line does not swear to the frame on screen"
    assert got["off"]["sat"] == [-180, 180, -85, 85]
    assert got["off"]["stamp"], "off did not restore the live stamp"


SECTORS = {"inst": "sat", "label": "Sectors · GOES-West (GOES-18)",
           "boxes": [{"key": "westcoast", "label": "West Coast US",
                      "ext": [-129, -108, 32, 50]},
                     {"key": "west_california", "label": "California",
                      "ext": [-125, -114, 32, 42.5]},
                     {"key": "west_meso2", "label": "Mesoscale Floater 2",
                      "ext": [-150, -140, 10, 20], "live": True}]}


def test_the_sectors_draw_switch_and_answer_the_smallest_box(satpage):
    """The flat picker's boxes, on the globe. They arrive pushed (the set
    is per bird), grow a rack row of their own, and answer a point with the
    SMALLEST box covering it -- fb_pickmap's rule, and the reason a floater
    inside a bigger sector is still reachable.

    They arrive SWITCHED OFF: the boxes are a chooser you enter, not an
    overlay that lives over the sky (see the chooser test below)."""
    got = _run(satpage, """
      const before = rack();
      const n = r.window.FB_SECTORS(%s);
      const idle = r.window.FB_LAYER().sectors;
      const shut = r.window.FB_SECTOR_AT(-120, 36);
      r.window.FB_LAYER('sectors', true);
      const at = {big: r.window.FB_SECTOR_AT(-127, 48),
                  small: r.window.FB_SECTOR_AT(-120, 36),
                  floater: r.window.FB_SECTOR_AT(-145, 15),
                  none: r.window.FB_SECTOR_AT(20, 50)};
      const rows = rack();
      const cleared = r.window.FB_SECTORS(null);
      console.log(JSON.stringify({before: before, n: n, idle: idle,
                                  shut: shut, at: at, rows: rows,
                                  cleared: cleared, after: rack()}));
    """ % json.dumps(SECTORS))
    assert "sectors" not in got["before"], "a page with no boxes grew a row"
    assert got["n"] == 3 and "sectors" in got["rows"]
    assert got["idle"] is False, "the boxes came up over the sky uninvited"
    assert got["shut"] is None, "a chooser that is shut still answered"
    assert got["at"]["big"]["key"] == "westcoast"
    assert got["at"]["small"]["key"] == "west_california", \
        "the wider box swallowed the one nested inside it"
    assert got["at"]["floater"]["key"] == "west_meso2"
    assert got["at"]["none"] is None, "a point outside every box matched one"
    assert got["cleared"] == 0 and "sectors" not in got["after"]


SECTORS_G = {
    "inst": "sat", "label": "Choose a sector",
    "groups": [{"key": "@CONUS", "label": "CONUS", "grp": True, "n": 2,
                "cur": True, "ext": [-125, -70, 25, 50]}],
    "boxes": [{"key": "texas", "label": "Texas", "bird": "GOES-East",
               "ext": [-107, -93, 25, 37], "group": "CONUS", "cur": True},
              {"key": "florida", "label": "Florida", "bird": "GOES-East",
               "ext": [-88, -79, 24, 31], "group": "CONUS", "cur": True},
              {"key": "fulldisk", "label": "Full Disk", "bird": "GOES-East",
               "ext": [-150, 0, -60, 60], "cur": True}]}


def test_the_chooser_drills_down_instead_of_dumping_every_box(satpage):
    """College of DuPage's actual shape, which is the point Evan was
    making: the sectors are not one flat sheet of boxes, they are an INDEX
    you drill through. So the chooser opens on the regions (plus the
    whole-domain views that belong to no region), a click on a region
    shows only its members and flies there, and only a member is a pick.

    Grouped through sector_map's own splitter, so the globe's regions are
    the flat picker's regions -- 136 sectors become nine regions and
    fifteen whole views on the index."""
    got = _run(satpage, """
      r.window.FB_SECTORS(%s);
      r.window.FB_LAYER('sectors', true);
      const cv = r.el('cv');
      function keys() {
        return r.window.FB_SECTOR_CHIPS().map(c => c.key).sort();
      }
      const index = keys();
      const grp = r.window.FB_SECTOR_CHIPS().filter(c => c.grp)[0];
      cv.dispatch('click', {clientX: grp.x, clientY: grp.y,
                            preventDefault: function () {}});
      const drilled = {pick: r.window.FB_TAKE_SECTOR(),
                       on: r.window.FB_LAYER().sectors, keys: keys()};
      const mem = r.window.FB_SECTOR_CHIPS().filter(c => !c.grp)[0];
      cv.dispatch('click', {clientX: mem.x, clientY: mem.y,
                            preventDefault: function () {}});
      const picked = {pick: r.window.FB_TAKE_SECTOR(),
                      on: r.window.FB_LAYER().sectors};
      console.log(JSON.stringify({index: index, drilled: drilled,
                                  picked: picked}));
    """ % json.dumps(SECTORS_G))
    # the index is the region and the loose whole view -- NOT the members
    assert got["index"] == ["@CONUS", "fulldisk"], got["index"]
    # a region drills in rather than picking
    assert got["drilled"]["pick"] is None, "a region was picked as a sector"
    assert got["drilled"]["on"] is True, "drilling closed the chooser"
    assert "@CONUS" not in got["drilled"]["keys"]
    assert set(got["drilled"]["keys"]) <= {"texas", "florida"}, \
        got["drilled"]["keys"]
    # ...and a member is the pick, which closes the chooser
    assert got["picked"]["pick"]["key"] in ("texas", "florida")
    assert got["picked"]["on"] is False


def test_a_displaced_label_still_picks_what_it_names(satpage):
    """The declutter moves a chip off its own box to find clear space, so
    the words "CONUS (44)" routinely sit over some other sector's ground.
    A reader aims at the WORD, so the word is the hit target -- clicking it
    picked whatever box happened to lie underneath before this."""
    got = _run(satpage, """
      r.window.FB_SECTORS(%s);
      r.window.FB_LAYER('sectors', true);
      const chips = r.window.FB_SECTOR_CHIPS();
      const grp = chips.filter(c => c.grp)[0];
      const cv = r.el('cv');
      cv.dispatch('click', {clientX: grp.x, clientY: grp.y,
                            preventDefault: function () {}});
      console.log(JSON.stringify({drilled: r.window.FB_LAYER().sectors,
                                  keys: r.window.FB_SECTOR_CHIPS()
                                          .map(c => c.key).sort(),
                                  chip: grp}));
    """ % json.dumps(SECTORS_G))
    # the click landed on the region's LABEL and drilled into that region,
    # whatever ground the chip had been pushed over
    assert got["drilled"] is True
    assert set(got["keys"]) <= {"texas", "florida"}, \
        "the label click picked something other than what it named"


def test_the_chooser_closes_when_you_pick_and_on_escape(satpage):
    """College of DuPage's shape, which is what this is copied from: the
    selection boxes are a page you go TO, and picking one takes you to the
    imagery. A hundred-odd boxes left drawn over the sector you just chose
    are the clutter the mode exists to end -- so a pick closes it, and Esc
    backs out of it without picking anything."""
    got = _run(satpage, """
      r.window.FB_SECTORS(%s);
      r.window.FB_LAYER('sectors', true);
      const cv = r.el('cv');
      let picked = null;
      outer:
      for (var y = 12; y < 780; y += 5) {
        for (var x = 12; x < 1260; x += 5) {
          cv.dispatch('click', {clientX: x, clientY: y,
                                preventDefault: function () {}});
          const p = r.window.FB_TAKE_SECTOR();
          if (p) { picked = p; break outer; }
        }
      }
      const afterPick = r.window.FB_LAYER().sectors;
      r.window.FB_LAYER('sectors', true);
      r.fire('keydown', {key: 'Escape'});
      const afterEsc = r.window.FB_LAYER().sectors;
      console.log(JSON.stringify({picked: !!picked, afterPick: afterPick,
                                  afterEsc: afterEsc}));
    """ % json.dumps(SECTORS))
    assert got["picked"], "no click hit a sector"
    assert got["afterPick"] is False, \
        "the boxes stayed up over the sector that was just picked"
    assert got["afterEsc"] is False, "Esc did not back out of the chooser"


def test_the_view_reports_the_pane_not_a_square_guess(satpage):
    """THE "IT NEVER GETS SHARPER" BUG. FB_VIEW fed the fetch its focus box
    off spanNow(), which for ortho is pi times the degrees actually on
    screen -- and applied that one number to BOTH axes, so a wide pane
    showing 65 x 32 degrees reported a 101-degree square. The overlay
    builder then sized the fine sheet for a view twice the size of the real
    one and handed back something coarser than the pane could show.

    So: the box must track the pane's own shape (wider than tall), must
    shrink as the camera closes in, and must still report the whole visible
    cap when the globe is pulled all the way out -- which is what keeps
    FOCUS_MAX_SPAN_DEG refusing to build a fine sheet for a hemisphere."""
    got = _run(satpage, """
      r.window.FB_AIM(-140, -95, 5, 33);       /* the Eastern Pacific box */
      const near = r.window.FB_VIEW();
      r.window.FB_AIM(-125, -115, 33, 39);     /* closer still */
      const closer = r.window.FB_VIEW();
      console.log(JSON.stringify({near: near, closer: closer}));
    """, width=1600, height=790)
    n, c = got["near"], got["closer"]
    wide = n["lon1"] - n["lon0"], n["lat1"] - n["lat0"]
    assert wide[0] > wide[1] * 1.5, \
        f"a 1600x790 pane reported a {wide[0]:.0f}x{wide[1]:.0f} box"
    assert 45 < wide[0] < 90, f"the box does not match the pane ({wide[0]:.0f})"
    assert (c["lon1"] - c["lon0"]) < wide[0] * 0.75, \
        "closing in did not shrink the box the fetch is aimed at"
    # ...and what the builder would now buy for that box
    assert 2800.0 / n["span"] > 37.9, \
        "the fine sheet would still be coarser than the old band ceiling"
    # The other edge, now that the box is COMPUTED rather than constant: a
    # globe pulled all the way out must still be refused a fine sheet, or
    # every refresh fetches three birds' worth of tiles for a hemisphere
    # the projection draws at about 3 px/deg. The source regex in
    # test_globe_overlays can only see the cap; this sees the answer.
    out = _run(satpage, """
      console.log(JSON.stringify(r.window.FB_VIEW()));
    """, width=1600, height=790)
    assert out["span"] > GO.FOCUS_MAX_SPAN_DEG, \
        f"a whole globe reports {out['span']:.0f}° and would be given a " \
        "fine sheet"
    assert GO._clip_focus([out["lon0"], out["lon1"],
                           out["lat0"], out["lat1"]],
                          list(GO.WORLD_EXTENT)) is None


def test_a_sector_click_is_handed_over_once(satpage):
    """The pick waits in the page until the launcher's poll comes for it --
    the road every picker here takes, because a page-ready race can only
    ever lose a click -- and it is handed over exactly once."""
    got = _run(satpage, """
      r.window.FB_SECTORS(%s);
      r.window.FB_LAYER('sectors', true);
      const cv = r.el('cv');
      let hit = null;
      outer:
      for (var y = 12; y < 780; y += 5) {
        for (var x = 12; x < 1260; x += 5) {
          cv.dispatch('click', {clientX: x, clientY: y,
                                preventDefault: function () {}});
          const p = r.window.FB_TAKE_SECTOR();
          if (p) { hit = p; break outer; }
        }
      }
      console.log(JSON.stringify({hit: hit,
                                  again: r.window.FB_TAKE_SECTOR()}));
    """ % json.dumps(SECTORS))
    assert got["hit"], "no click anywhere on the globe hit a sector"
    assert got["hit"]["inst"] == "sat"
    assert got["hit"]["key"] in ("westcoast", "west_california", "west_meso2")
    assert len(got["hit"]["ext"]) == 4
    assert got["again"] is None, "the same pick was handed over twice"


def test_the_sectors_switch_off_without_touching_the_overlays(satpage):
    """One rack row, one layer: switching the boxes off must not disturb
    the imagery under them, and must stop them answering the pointer."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_SECTORS(%s);
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('sectors', false);   /* the chooser starts shut */
      const off = {at: r.window.FB_SECTOR_AT(-120, 36),
                   sat: r.window.FB_OVERLAY_STATE().sat};
      r.window.FB_LAYER('sectors', true);
      const on = {at: r.window.FB_SECTOR_AT(-120, 36)};
      console.log(JSON.stringify({off: off, on: on}));
    """ % json.dumps(SECTORS))
    assert got["off"]["at"] is None, "a switched-off box still answered"
    assert got["off"]["sat"] == "12:10 UTC", "the imagery went with them"
    assert got["on"]["at"]["key"] == "west_california"


def test_the_rack_names_the_layer_for_what_it_is(satpage):
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      console.log(JSON.stringify(
          {html: r.el('lay').innerHTML.indexOf('GeoColor imagery') >= 0}));
    """)
    assert got["html"], "the rack row does not say what the satellite shows"


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Every QProcess this module might start, RECORDED rather than run --
    a panel test must not spawn a real five-bird mosaic build."""
    from PyQt6.QtCore import QProcess
    seen = []
    monkeypatch.setattr(QProcess, "start",
                        lambda self, *a: seen.append(tuple(a)))
    return seen


def _view_fetches(started):
    """The reader-driven fetches among the processes a test recorded — the
    background globe warm runs through the same builder and would
    otherwise read as one."""
    return [argv for _exe, argv in started if "--prewarm" not in argv]


def _whole_image(panel, frames=1):
    """Put a COMPLETE picture on the panel's page.

    The fetch order turns on this state: a box only reaches the builder
    once the whole image is already up (SatRadGlobePanel._whole_image_up),
    so a test about the sharpening pass has to say that the page holds
    one. Returns the panel so it can be used inline."""
    panel._blob = '{"sat":{"sheets":[]}}'
    panel._stamp = hash(panel._blob)
    panel._have = panel.wanted()
    panel._product_have = panel.product_wanted()
    panel._stride_have = panel.stride_wanted()
    panel._frames_have = frames
    return panel


def _blank_page(panel):
    """...and take it away again -- the panel fixture is module-scoped."""
    panel._blob, panel._stamp, panel._have = "", None, ()
    panel._product_have, panel._stride_have = "", 1
    panel._frames_have, panel._focus = 1, None
    panel._base_want = panel._base_have = 0
    panel._base_due, panel._base_warms = False, 0


@pytest.fixture(scope="module")
def panel():
    """One SatRadGlobePanel, no launcher: unlike the meso pane it is
    self-contained -- its loop, its bundle file and its switches all live on
    the widget, which is the point the twin note in its docstring makes."""
    global _APP
    from PyQt6.QtWidgets import QApplication
    global _PANEL
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    _PANEL = frostbyte_gui.SatRadGlobePanel()
    return _PANEL


@pytest.fixture
def sent(panel, monkeypatch):
    seen = []

    def _run(js, cb=None):
        seen.append(js)
        if cb is not None:
            cb(None)
        return True

    monkeypatch.setattr(panel, "_run_js", _run)
    return seen


def test_the_imagery_tab_opens_with_the_sky_on(panel):
    """The OPPOSITE default from the meso pane's all-off switches, on
    purpose: there the overlays decorate an analysis someone chose; here
    the imagery and the echoes ARE the tab. Hazards stay opt-in -- a
    US-only feed on a worldwide instrument."""
    assert panel.wanted() == ("sat", "radar")
    assert not panel.sw_nws.isChecked()


def test_the_fetch_speaks_imagery_and_keeps_its_own_bundle(panel, started):
    """Rules 1 and 3 at the panel's mouth: the subprocess argv carries
    --sat-mode imagery, and the bundle path is satrad_overlay.json -- never
    the meso pane's overlay.json, which holds the other reading."""
    try:
        _whole_image(panel)
        panel._start_fetch(("sat", "radar"), panel._bundle_path(),
                           [-100.0, -80.0, 30.0, 45.0], True)
        assert started, "no fetch was started"
        _exe, argv = started[-1]
        assert "--sat-mode" in argv and "imagery" in argv
        assert "--focus" in argv
        assert "--frames" not in argv, "the light rota asked for a loop"
        assert os.path.basename(panel._bundle_path()) == "satrad_overlay.json"
    finally:
        panel._proc = None
        _blank_page(panel)


def test_the_zoom_is_the_last_thing_the_loading_answers_to(panel, started):
    """EVAN, WATCHING A GLOBE ASSEMBLE ITSELF: "you need to base the
    loading on the zoom last, always sharpen after the entire image is
    loaded."

    So the box in view reaches the builder only once the page is already
    wearing a whole picture. A page holding nothing gets the un-aimed
    pass -- the globe at its own resolution, every layer, every frame --
    and the fine sheets for wherever the reader is looking are the pass
    that runs after it."""
    box = [-100.0, -80.0, 30.0, 45.0]
    try:
        _blank_page(panel)
        panel._start_fetch(panel.wanted(), panel._bundle_path(), box, True)
        argv = _view_fetches(started)[-1]
        assert "--focus" not in argv, \
            "the first pass was aimed at the view instead of the world"
        assert "--stage" not in argv, \
            "a whole-image pass staged a half-drawn one"

        # ...and now the picture is up, so the same ask sharpens it.
        panel._proc = None
        _whole_image(panel)
        panel._start_fetch(panel.wanted(), panel._bundle_path(), box, True)
        argv = _view_fetches(started)[-1]
        assert "--focus" in argv, "a complete picture was never sharpened"
    finally:
        panel._proc = None
        _blank_page(panel)


def test_a_fresh_aimed_bundle_is_not_refetched(panel, started):
    panel._start_fetch(("sat",), panel._bundle_path(), None, False)
    assert not started, "a fresh bundle with an unmoved view refetched"
    assert panel._proc is None


def test_the_drift_test_is_the_launchers(panel):
    """First look always fetches; standing still does not; zooming past the
    ratio does -- the meso loop's exact policy, on this pane's own memory."""
    box = [-100.0, -80.0, 30.0, 45.0]
    panel._focus = None
    assert panel._drifted(box) is True, "the first look did not fetch"
    panel._focus = list(box)
    assert panel._drifted(box) is False
    assert panel._drifted([-99.0, -81.0, 30.5, 44.5]) is False
    assert panel._drifted([-95.0, -85.0, 34.0, 41.0]) is True, "a zoom hid"
    assert panel._drifted(None) is False
    panel._focus = None


def test_every_switch_survives_being_ticked(panel, sent):
    """The meso pane's tripwire, on the twin.

    _on_toggled ended with an anonymous three-key dict of status lines
    indexed with [key], so a fourth switch added to OVERLAY_LAYERS would
    wire the layers correctly and still raise on the way out -- which is
    precisely what the analysis pane's surface-analysis switch did. This
    panel has no fourth switch today; this is what makes sure adding one
    cannot rediscover the crash.
    """
    assert set(frostbyte_gui.SatRadGlobePanel.OVERLAY_STATUS) == \
        set(frostbyte_gui.SatRadGlobePanel.OVERLAY_LAYERS)
    for key, layers in frostbyte_gui.SatRadGlobePanel.OVERLAY_LAYERS.items():
        sw = {"sat": panel.sw_sat, "radar": panel.sw_radar,
              "nws": panel.sw_nws}[key]
        sw.blockSignals(True)           # drive the handler, not the widget
        try:
            for on in (True, False):
                del sent[:]
                panel._on_toggled(key, on)
                for layer in layers:
                    want = "'%s', %s" % (layer, "true" if on else "false")
                    assert [j for j in sent if want in j], (key, layer, on)
        finally:
            sw.blockSignals(False)
    assert panel.status.text()


def test_a_switch_drives_the_viewers_layers_hard(panel, sent):
    """A real gesture overrules a rack choice; the NWS switch fans out to
    the four hazard layers exactly as the meso panel's does."""
    panel.sw_nws.blockSignals(True)     # drive the handler, not the widget
    try:
        panel._on_toggled("nws", True)
    finally:
        panel.sw_nws.blockSignals(False)
    for layer in ("wwa", "spcww", "disc", "otlk"):
        assert [j for j in sent if "'%s', true" % layer in j], layer
    assert not [j for j in sent if ", true, true" in j], "the gesture was soft"


def test_the_re_arm_is_soft(panel, sent):
    panel._push_layers()
    assert [j for j in sent if "'sat', true, true)" in j]
    assert [j for j in sent if "'wwa', false, true)" in j]
    assert not [j for j in sent if "'sat', true);" in j]


def test_the_bundle_push_escapes_the_script_closer(panel, tmp_path,
                                                   monkeypatch, sent):
    """The blob is pasted into a <script>-hosted call; a '</' in a headline
    would end the element early. The meso loop's rule, kept."""
    p = tmp_path / "satrad_overlay.json"
    p.write_text('{"sat": {"label": "a</script>b", "sheets": []}}')
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    panel._fetch_done(("sat",), 0, [-100.0, -80.0, 30.0, 45.0])
    assert "</" not in panel._blob.replace("<\\/", "")
    assert panel._have == ("sat",)
    assert panel._focus == [-100.0, -80.0, 30.0, 45.0]
    assert [j for j in sent if "FB_OVERLAY(" in j]
    panel._blob, panel._have, panel._focus, panel._stamp = "", (), None, None


def test_the_rail_dials_shape_the_fetch_and_stream_the_tail(
        panel, sent, tmp_path, monkeypatch):
    """The rail's NEXLAB dials are the loop's shape: 96 frames at 2n rides
    the argv as --frames 96 --frame-stride 2, and after the fetch the
    panel streams the older cached buckets onto the page in chunks --
    world sheet always, the fine sheet only when it was built for the box
    in view."""
    import fb_globe_overlays as GO
    from datetime import datetime as _dt

    class _Owner:
        _satrad_loop_frames = 96
        _satrad_loop_stride = 2
    monkeypatch.setattr(panel, "_owner", _Owner())
    panel.sw_loop.blockSignals(True)
    panel.sw_loop.setChecked(True)
    panel.sw_loop.blockSignals(False)
    try:
        assert panel.frames_wanted() == 96
        assert panel.stride_wanted() == 2
        monkeypatch.setattr(panel, "_frame_cache_dir",
                            lambda: str(tmp_path))
        monkeypatch.setattr(GO, "_loop_anchor",
                            lambda: _dt(2026, 9, 6, 12, 0))
        # two tail buckets on disk (2n spacing), one with a fine half for
        # the CURRENT box and one whose fine half was another view's
        panel._focus = [-106.0, -66.0, 23.0, 39.0]
        tag = GO._imagery_resolve(panel.product_wanted())[3]
        # i >= 9 at 2n spacing: buckets BEHIND the embedded newest eight
        for bucket, box in (("202609060840", [-106.0, -66.0, 23.0, 39.0]),
                            ("202609060900", [0.0, 30.0, 0.0, 30.0])):
            GO._frame_cache_write(
                str(tmp_path), "sat_%s_%s" % (tag, bucket),
                [-180, 180, -85, 85], 6.0,
                {"valid": bucket, "sheets": [{"img": "AAAA",
                                              "extent": [-180, 180, -85, 85],
                                              "valid": bucket}]})
            GO._frame_cache_write(
                str(tmp_path), "satf_%s_%s" % (tag, bucket), box, 20.0,
                {"valid": bucket, "sheets": [{"img": "BBBB", "extent": box,
                                              "valid": bucket}]})
        panel._ready = True
        panel._stamp = "x"
        panel._more_sig = None
        del sent[:]
        panel._push_more_frames()
        more = [js for js in sent if "FB_FRAMES_MORE" in js]
        assert more, "the tail never streamed"
        frames = []
        for js in more:
            frames += json.loads(js[js.index("("):].split("'sat', ", 1)[1]
                                 .rsplit(");", 1)[0])
        assert [f["valid"] for f in frames] == ["202609060840",
                                                "202609060900"], \
            "the tail is not oldest-first"
        assert len(frames[0]["sheets"]) == 2, \
            "the matching fine half was dropped"
        assert len(frames[1]["sheets"]) == 1, \
            "another view's fine half was streamed"
        # the same signature streams once
        del sent[:]
        panel._push_more_frames()
        assert not [js for js in sent if "FB_FRAMES_MORE" in js], \
            "an unchanged loop re-streamed its tail"
    finally:
        panel.sw_loop.blockSignals(True)
        panel.sw_loop.setChecked(False)
        panel.sw_loop.blockSignals(False)
        panel._ready = False
        panel._focus = None
        panel._more_sig = None
        panel._stop_prewarm()
        panel._proc = None


def test_the_bars_play_press_flips_the_loop_switch(panel):
    """The page's ▶ with no frames rides the sector poll (FB_TAKE_PLAY);
    when it lands here it checks the panel's own Loop switch, whose
    toggle handler is what buys the frames fetch -- one road into the
    loop, whichever side of the wire the gesture started on."""
    try:
        assert not panel.sw_loop.isChecked()
        panel._sector_picked('{"on": false, "play": true}')
        assert panel.sw_loop.isChecked(), "the play ask never reached Loop"
        panel._sector_picked('{"on": false, "play": false}')
        assert panel.sw_loop.isChecked(), "a quiet poll unchecked the loop"
    finally:
        panel.sw_loop.blockSignals(True)
        panel.sw_loop.setChecked(False)
        panel.sw_loop.blockSignals(False)
        panel._stop_prewarm()
        panel._proc = None


def test_the_loop_switch_buys_a_frames_fetch(panel, started, sent, tmp_path,
                                             monkeypatch):
    """Off, the fetch is the light single-frame rota it always was; on, the
    argv carries --frames and the per-bucket cache -- and a YOUNG bundle
    without frames is stale anyway, because "the loop was off when this was
    built" is not an answer to "play me the loop"."""
    p = tmp_path / "satrad_overlay.json"
    p.write_text('{"sat": null, "radar": null}')
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    panel._ready = True
    panel._blob = "{}"
    panel._have = ("sat", "radar")
    panel._frames_have = 1
    panel._product_have = panel.product_wanted()
    try:
        panel._tick()
        assert not _view_fetches(started), \
            "a fresh aimed single-frame bundle refetched"
        panel._stop_prewarm()
        panel.sw_loop.blockSignals(True)
        panel.sw_loop.setChecked(True)
        panel.sw_loop.blockSignals(False)
        assert panel.frames_wanted() == panel.LOOP_FRAMES
        panel._tick()
        assert _view_fetches(started), "the loop never fetched its frames"
        argv = _view_fetches(started)[-1]
        assert "--frames" in argv and str(panel.LOOP_FRAMES) in argv
        assert "--frame-cache" in argv
        assert argv[argv.index("--frame-cache") + 1].endswith("satrad_frames")
        panel._proc = None
        # ...and the BUNDLE answers how many frames there are, not the ask.
        # The builder makes a handful of uncached buckets per run, so a deep
        # loop comes back short on purpose and says so in sat.loop; believing
        # the ask instead is what let a nine-of-twenty-four fetch look
        # finished to the tick above.
        p.write_text(json.dumps({
            "sat": {"label": "sky", "product": panel.product_wanted(),
                    "sheets": [],
                    "loop": {"want": panel.LOOP_FRAMES,
                             "have": panel.LOOP_FRAMES, "built": 2}},
            "radar": {"label": "echoes", "sheets": []}}))
        panel._fetch_done(("sat", "radar"), 0, None, panel.LOOP_FRAMES)
        assert panel._frames_have == panel.LOOP_FRAMES
        del started[:]
        panel._tick()
        assert not _view_fetches(started), \
            "a frames-carrying fresh bundle refetched"
    finally:
        panel._stop_prewarm()
        panel.sw_loop.blockSignals(True)
        panel.sw_loop.setChecked(False)
        panel.sw_loop.blockSignals(False)
        panel._ready = False
        panel._proc = None
        panel._blob, panel._have, panel._stamp = "", (), None
        panel._frames_have = 1
        panel._focus = None


def test_a_moving_view_is_not_chased(panel, started, tmp_path,
                                     monkeypatch):
    """THE "IT NEVER SHARPENS" BUG, panel half. A pan or a zoom is a burst
    of movement; firing on its first frame aims a minute-long fetch at
    ground the reader is still travelling through, and the poll that
    notices they have arrived then has to throw it away and start again.
    So a drifted view has to HOLD STILL before it is worth fetching."""
    p = tmp_path / "satrad_overlay.json"
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    still = [-40.0, -10.0, 10.0, 30.0]

    # The page answers FB_VIEW with where the camera actually is, so the
    # fetch this earns carries a real --focus the way it does in the app.
    def _js(js, cb=None):
        if cb is not None:
            cb(json.dumps({"lon0": still[0], "lon1": still[1],
                           "lat0": still[2], "lat1": still[3],
                           "span": still[1] - still[0], "mode": "ortho"})
               if "FB_VIEW" in js else "null")
        return True

    monkeypatch.setattr(panel, "_run_js", _js)
    panel._ready = True
    panel._focus = [-100.0, -90.0, 30.0, 40.0]
    # a complete picture is already on the page, so what a settled view
    # earns here is the SHARPENING pass (see _whole_image_up)
    _whole_image(panel)
    try:
        # travelling: every poll lands somewhere new, and none of them fetch
        for i in range(8):
            panel._view_moved([-60.0 - i, -20.0 - i, 10.0, 30.0])
        assert not started, "the fetch chased a view that was still moving"
        # ...and now it stops. One poll to record where it landed, then
        # SETTLE_POLLS more to confirm it held there.
        for _ in range(panel.SETTLE_POLLS + 1):
            panel._view_moved(still)
        assert started, "a settled view never earned its fetch"
        assert len(started) == 1, "one settle, one fetch"
        _exe, argv = started[-1]
        assert "--focus" in argv
        # the world-sheet cache rides every fetch, not just a looping one
        assert "--frame-cache" in argv
    finally:
        panel._ready = False
        panel._proc = None
        panel._settle, panel._settle_box = 0, None
        _blank_page(panel)


def test_the_boot_warm_starts_once_and_the_panel_defers_to_it(gui, started,
                                                              monkeypatch):
    """"that really should be done during the splash screen." The launcher
    starts ONE warm under the splash, aimed outward from the opening
    bird's disk; a second call is a no-op, and the panel's own idle warm
    stands down while it runs — two warms at once is twice the connections
    to a public service for the same tiles."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("without QtWebEngine the boot warm stands down on purpose: nothing would read the tiles")
    gui._satrad_boot_warm = None
    try:
        gui._satrad_warm_start()
        assert started, "the boot warm never started"
        _exe, argv = started[-1]
        assert "--prewarm" in argv and "--prewarm-first" in argv
        lon = float(argv[argv.index("--prewarm-first") + 1])
        assert -180.0 <= lon <= 180.0
        assert gui.satrad_warm_running() is True
        n = len(started)
        gui._satrad_warm_start()
        assert len(started) == n, "a second boot warm was started"
        # the panel stands down while the boot warm runs
        p = frostbyte_gui.SatRadGlobePanel.__new__(
            frostbyte_gui.SatRadGlobePanel)
        p._proc = None
        p._prewarm = None
        p._ready = True
        p._owner = gui
        p.isVisible = lambda: True
        p.wanted = lambda: ("sat",)
        frostbyte_gui.SatRadGlobePanel._maybe_prewarm(p)
        assert p._prewarm is None, \
            "the panel warmed on top of the splash's warm"
        assert len(started) == n
    finally:
        proc = gui._satrad_boot_warm
        gui._satrad_boot_warm = None
        if proc is not None:
            proc.deleteLater()


def test_the_globe_warms_when_idle_and_yields_to_a_real_fetch(panel, started,
                                                              tmp_path,
                                                              monkeypatch):
    """Evan, on fresh ground that opened blocky: "please do that for the
    entire globe". So an idle pane fills the rest of the planet in rather
    than waiting to be asked -- and the moment the reader's own view needs
    something, the warm gets out of the way. Whatever it had already built
    is on disk and still counts."""
    p = tmp_path / "satrad_overlay.json"
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    monkeypatch.setattr(panel, "_run_js", lambda js, cb=None:
                        (cb(None) if cb else None) or True)
    panel._ready = True
    panel._focus = [-100.0, -90.0, 30.0, 40.0]
    # a whole picture on the page, so the fetch below is the SHARPENING
    # pass rather than the un-aimed one that comes before it
    _whole_image(panel)
    try:
        # nothing due for the view: the idle path warms the globe
        panel._start_fetch(("sat",), str(p), [-100.0, -90.0, 30.0, 40.0],
                           False)
        assert panel._prewarm is not None, "an idle pane warmed nothing"
        assert started, "the warm never started a process"
        _exe, argv = started[-1]
        assert "--prewarm" in argv and str(panel.PREWARM_LEVEL) in argv
        assert "--frame-cache" in argv
        assert "--focus" not in argv, "the warm is not a view fetch"
        # ...and a real fetch preempts it
        n = len(started)
        panel._start_fetch(("sat",), str(p), [10.0, 40.0, 30.0, 45.0], True)
        assert panel._prewarm is None, "the warm kept running under a fetch"
        assert len(started) > n, "the real fetch never started"
        assert "--focus" in started[-1][1]
    finally:
        panel._stop_prewarm()
        panel._ready = False
        panel._proc = None
        _blank_page(panel)


def test_an_aim_speaks_to_the_page_and_earns_a_hidden_tick(panel, sent,
                                                           started,
                                                           tmp_path,
                                                           monkeypatch):
    """A pick is a real gesture: the globe flies (FB_AIM), and the fetch it
    earns runs even while the pane is hidden -- ONCE. A hidden pane with no
    aim pending stays silent, because a globe nobody is looking at must not
    fetch five birds on a timer.

    The bundle path is REDIRECTED, and that is not decoration: pointed at
    the real preview tree this test passes on a clean machine and fails on
    a developer's, because the app itself leaves a fresh satrad_overlay.json
    there and _adopt rightly reads it -- at which point nothing is stale and
    the correct answer is not to fetch. A panel test must never be able to
    read what the running launcher wrote.
    """
    monkeypatch.setattr(panel, "isVisible", lambda: False)
    monkeypatch.setattr(panel, "_bundle_path",
                        lambda: str(tmp_path / "satrad_overlay.json"))
    panel._blob, panel._have = "", ()
    panel._ready = True
    try:
        assert panel.aim([-105.0, -95.0, 30.0, 40.0]) is True
        assert [j for j in sent if "FB_AIM" in j and "-105.000" in j]
        assert started, "the aimed tick never fetched while hidden"
        n = len(started)
        panel._proc = None
        panel._tick()                    # the next hidden tick is silent
        assert len(started) == n, "a hidden pane kept fetching after the aim"
        assert panel.aim("nonsense") is False
    finally:
        panel._ready = False
        panel._proc = None
        panel._aim_hot = False
        panel._blob, panel._have, panel._stamp = "", (), None


# ---------------------------------------------------------------------------
# The tab
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def gui():
    global _APP, _GUI
    from PyQt6.QtWidgets import QApplication
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    _GUI = frostbyte_gui.WeatherLauncherApp()
    return _GUI


def test_a_sector_pick_aims_the_globe(gui):
    """The pick's real job (combos, Generate) happens first and must not
    depend on the globe; the aim rides behind it with the sector's own
    extent, from both instruments' panels."""
    aimed = []

    class _Stub:
        def aim(self, extent):
            aimed.append(list(extent))
            return True

    old = gui.satrad_globe
    gui.satrad_globe = _Stub()
    picks = [(gui._on_sat_panel_pick,
              {"extent": [-140.0, -90.0, 10.0, 45.0]}),
             (gui._on_radar_panel_pick, {"key": None, "extent": None}),
             (gui._on_radar_panel_pick,
              {"extent": [-100.0, -90.0, 30.0, 40.0],
               "label": "Custom box", "world": False})]
    try:
        for fn, info in picks:
            try:
                fn(info)
            except Exception:
                pass  # the combo cascades may object to a bare info dict...
    finally:
        gui.satrad_globe = old
        # ...and put the VIEW back with it. A pick rehomes the globe, and
        # with a stub standing in for one _apply_satrad_view reads the tab
        # as globe-up and fronts both hosts. Restoring the attribute alone
        # left the launcher — which is module-scoped, so it is the same
        # launcher the next test reads — showing globe hosts with no globe
        # in them, which is exactly what the next test asserts cannot
        # happen. It has been failing on this since it was written.
        gui._apply_satrad_view()
    # ...but the aim must have ridden along regardless
    assert [-140.0, -90.0, 10.0, 45.0] in aimed
    assert [-100.0, -90.0, 30.0, 40.0] in aimed
    assert len(aimed) == 2, "a pick with no extent still moved the camera"


def test_the_sectors_cover_every_bird_not_just_the_combos(gui):
    """Evan: "i need sectors for ALL satellites". The flat picker shows one
    bird because it is framed on one bird's disk; the globe is the whole
    planet, so every bird's boxes ride it -- each carrying the bird that
    renders it, so a click can move the combo there, and the current bird's
    marked so the drawing can keep them legible among the rest."""
    import sector_map as _SM
    pay = gui._satrad_sector_payload()
    assert pay["inst"] == "sat"
    keys = {b["key"] for b in pay["boxes"]}
    cur = gui.sat_bird.currentText()
    # every bird's sectors are in there, not one bird's worth
    one = {k for l, k in
           ((gui.SATELLITES.get(cur) or {}).get("sectors") or {}).items()}
    assert len(keys) > len(one) * 1.5, \
        f"only {len(keys)} boxes — the other birds' sectors are missing"
    assert all(b.get("bird") for b in pay["boxes"]), "a box has no bird"
    # ...and they arrive GROUPED, so the chooser opens on an index a reader
    # can take in rather than on every box at once
    groups = pay.get("groups") or []
    assert groups, "the sectors came through ungrouped"
    index = len(groups) + sum(1 for b in pay["boxes"] if not b.get("group"))
    assert index < len(pay["boxes"]) / 3, \
        f"the index is {index} boxes against {len(pay['boxes'])} sectors"
    named = {g["label"] for g in groups}
    assert all(b["group"] in named
               for b in pay["boxes"] if b.get("group")), \
        "a sector claims a region that is not on the index"
    assert all(g.get("grp") and g.get("n") for g in groups)
    assert any(b.get("cur") for b in pay["boxes"]), "no box is the current bird's"
    # a Himawari sector really is reachable from a GOES session
    hima = [b for b in pay["boxes"] if "Himawari" in b["bird"]]
    assert hima, "no Himawari sector on the globe"
    # ...and every box names ground that exists
    for b in pay["boxes"]:
        w, e, s, n = b["ext"]
        assert e > w and n > s, f"{b['key']} is not a box"


def test_a_globe_pick_moves_the_bird_before_the_sector(gui):
    """A Himawari box clicked from a GOES session has to set the BIRD
    first — the sector combo is repopulated by that change, and a label
    pushed into the old bird's list lands nowhere."""
    seen = {}
    gui._on_sat_panel_pick = lambda info: seen.update(info)
    try:
        gui._on_globe_sector_pick({"inst": "sat", "key": "himawari_japan",
                                   "label": "Japan", "bird": "Himawari-9",
                                   "ext": [125.0, 150.0, 25.0, 47.0]})
    finally:
        del gui._on_sat_panel_pick
    assert seen.get("bird") == "Himawari-9", \
        "the pick kept the combo's bird and would have dropped the sector"
    assert seen.get("label") == "Japan"


def test_the_globe_lives_inside_both_pages_not_a_third_tab(gui):
    """Rule 4, plus the boot rule: two child tabs only, each carrying a
    hidden globe host BEHIND its picker, and no QWebEngineView exists
    until the window is up -- construction must stay cheap for every test
    that builds a launcher and never looks at this tab."""
    sub = gui.satrad_subtabs
    names = [sub.tabText(i).replace("&", "") for i in range(sub.count())]
    assert names == ["Satellite", "Radar"], "the globe grew a tab of its own"
    assert gui.satrad_globe is None, "a web view was built mid-construction"
    assert set(gui._satrad_globe_hosts) == {"sat", "radar"}
    assert all(h.isHidden() for h in gui._satrad_globe_hosts.values()), \
        "a globe host fronts the page before the globe exists"
    assert not gui.sat_map_panel.isHidden()
    assert len(gui._satrad_globe_btns) == 2, "a picker lost its 🌍 door"
    assert gui._satrad_view == "globe", "the tab's default promise moved"
    assert "Globe" not in frostbyte_gui.SATRAD_SUBTAB_HINTS


def test_the_view_toggle_swaps_and_rehomes_the_one_globe(gui):
    """🌍 fronts the globe on BOTH pages at once (one earth, one mode) and
    the single panel follows the current page — the Tropical borrow; 🗺
    brings the pickers back with every host tucked away."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    hosts = gui._satrad_globe_hosts
    try:
        gui._set_satrad_view("globe", save=False)
        assert gui.satrad_globe is not None
        assert gui.sat_map_panel.isHidden() and gui.radar_map_panel.isHidden()
        assert not any(h.isHidden() for h in hosts.values())
        assert gui.satrad_globe.parentWidget() is hosts["sat"], \
            "the globe did not open on the current page"
        gui.satrad_subtabs.setCurrentIndex(1)          # Radar
        assert gui.satrad_globe.parentWidget() is hosts["radar"], \
            "the globe did not follow the page"
        gui.satrad_subtabs.setCurrentIndex(0)
        assert gui.satrad_globe.parentWidget() is hosts["sat"]
        gui._set_satrad_view("map", save=False)
        assert not gui.sat_map_panel.isHidden()
        assert not gui.radar_map_panel.isHidden()
        assert all(h.isHidden() for h in hosts.values())
    finally:
        gui._satrad_view = "globe"
        gui.satrad_subtabs.setCurrentIndex(0)


# ---------------------------------------------------------------------------
# The full globe loads before anything sharpens
# ---------------------------------------------------------------------------
def test_an_outage_tile_is_neither_shipped_nor_fresh_once_the_bird_is_back(
        sm, anchored, tmp_path):
    """2026-09-25: EUMETView was down for an hour. The world sheet and the
    warm's base tiles built in that hour carried the SLIDER birds alone;
    when the Meteosats came back the next world sheet had them, and the
    warm -- judging by age -- kept calling the outage tiles fresh and
    kept shipping them over a world that knew better. A tile wins over
    the world sheet wherever it has pixels, so GOES-19's limb ended in a
    hard line against the Meteosat rendering, and the view sharpened on
    top of that. Evan: "please fix it for good."

    A cached tile is judged against the world it is about to sit on: a
    bird the world has whose disk reaches the tile's box must be in the
    tile, or it is neither shipped nor fresh, and the warm rebuilds it."""
    tag = GO._imagery_resolve(GO.SAT_DEFAULT_PRODUCT)[3]
    z = GO.WORLD_BASE_LEVEL
    tx, ty = 2, 1                 # -60..0 x -30..30: both fake birds see it
    box = GO._focus_tile_box(z, tx, ty)
    ppd = GO._focus_level_ppd(z)
    # ten minutes old against the anchored noon: fresh by age
    GO._frame_cache_write(
        str(tmp_path), "tile_%s_%d_%d_%d_202609061150" % (tag, z, tx, ty),
        box, ppd,
        {"valid": "x", "sheets": [{"img": "AA", "valid": "x",
                                   "source": "CIRA SLIDER · goes-19",
                                   "extent": [round(v, 4) for v in box]}]})
    both = ["goes-19", "meteosat-0deg"]
    # unjudged, it reads as it always did; judged against a two-bird
    # world it does not stand, however young
    assert GO._tile_newest(str(tmp_path), tag, z, tx, ty, box, ppd) \
        is not None
    assert GO._tile_newest(str(tmp_path), tag, z, tx, ty, box, ppd,
                           birds=both) is None
    assert GO._tile_is_fresh(str(tmp_path), tag, z, tx, ty) is True
    assert GO._tile_is_fresh(str(tmp_path), tag, z, tx, ty, box=box,
                             birds=both) is False
    # ...a one-bird world is exactly what it was built for
    assert GO._tile_newest(str(tmp_path), tag, z, tx, ty, box, ppd,
                           birds=["goes-19"]) is not None
    # the bundle neither ships it nor counts it: the base is short
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                       frame_cache=str(tmp_path))
    ext = [round(v, 4) for v in box]
    assert not any(sh["extent"] == ext for sh in out["sheets"]), \
        "the outage tile was shipped over a world that has the bird"
    assert out["base"]["want"] > 0
    assert out["base"]["have"] < out["base"]["want"], out["base"]
    # ...and the warm rebuilds it from both birds, after which it stands
    GO.prewarm(levels=z, cache_dir=str(tmp_path))
    sh = GO._tile_newest(str(tmp_path), tag, z, tx, ty, box, ppd,
                         birds=both)
    assert sh is not None, "the warm left the outage tile in place"
    assert "meteosat-0deg" in sh["source"]
    out = GO.satellite(ppd=2.0, mode=GO.SAT_MODE_IMAGERY,
                       frame_cache=str(tmp_path))
    assert out["base"]["have"] == out["base"]["want"], out["base"]


def test_a_tile_built_through_an_outage_is_not_cached_as_the_sky(sm, anchored,
                                                                 tmp_path):
    """The other half: while a bird the world has is not answering for a
    box, the tile is dropped rather than cached -- coverage alone let a
    GOES-19-only tile through wherever the missing Meteosat's ground was
    mostly under GOES-19's own disk."""
    _w, got, _st, fits, cov = GO._world_pass(
        list(GO.WORLD_EXTENT), 2.0,
        lambda b, p, t, fits=None: GO._imagery_mosaic(b, p, max_tiles=t,
                                                      fits=fits),
        GO._imagery_source, True, str(tmp_path), 12, tag="img")
    assert sorted(got) == ["goes-19", "meteosat-0deg"]
    z = GO.WORLD_BASE_LEVEL
    box = GO._focus_tile_box(z, 2, 1)
    real = GO._imagery_mosaic

    def _one_bird(extent, ppd, **kw):
        kw["birds"] = ["goes-19"]                 # the Meteosat is down
        return real(extent, ppd, **kw)

    with mock.patch.object(GO, "_imagery_mosaic", _one_bird):
        sh = GO._build_focus_tile(
            "tile_img_%d_2_1_202609061200" % z, box, GO._focus_level_ppd(z),
            lambda b, p, t: GO._imagery_mosaic(b, p, max_tiles=t),
            fits, cov, list(GO.WORLD_EXTENT), str(tmp_path),
            GO._imagery_source, True, 12, birds=got)
    assert sh is None, "a one-bird tile was cached under a two-bird world"
    assert not list(tmp_path.glob("tile_img_%d_2_1_*" % z))
    # both answering: built, and the record says from whom
    sh = GO._build_focus_tile(
        "tile_img_%d_2_1_202609061200" % z, box, GO._focus_level_ppd(z),
        lambda b, p, t: GO._imagery_mosaic(b, p, max_tiles=t),
        fits, cov, list(GO.WORLD_EXTENT), str(tmp_path),
        GO._imagery_source, True, 12, birds=got)
    assert sh is not None
    rec = json.load(open(tmp_path / ("tile_img_%d_2_1_202609061200.json" % z)))
    assert sorted(rec["frame"]["birds"]) == ["goes-19", "meteosat-0deg"]
    assert 0.0 < rec["frame"]["cover"] <= 1.0


def test_no_sharpening_until_the_full_globe_has_loaded(panel, started,
                                                       tmp_path, monkeypatch):
    """"DO NOT SHARPEN IMAGES UNTIL THE FULL GLOBE HAS LOADED." The panel
    reads the builder's base census (sat.base) and, while it is short:
    a fresh bundle earns no fetch at all but the warm that builds the
    base; a stale one is refetched UN-AIMED; the status says the globe is
    still loading rather than Live. The warm closing the base level owes
    one refetch (base_warmed), and only a complete base lets a box out."""
    p = tmp_path / "satrad_overlay.json"
    monkeypatch.setattr(panel, "_bundle_path", lambda: str(p))
    monkeypatch.setattr(panel, "isVisible", lambda: True)
    monkeypatch.setattr(panel, "_run_js", lambda js, cb=None:
                        (cb(None) if cb else None) or True)
    monkeypatch.setattr(panel, "wake", lambda: None)
    panel._ready = True
    box = [-100.0, -90.0, 30.0, 40.0]
    _whole_image(panel)
    panel._base_want, panel._base_have = 18, 16
    try:
        assert not panel._whole_image_up(), "a short base counted as whole"
        # fresh bundle, short base: no fetch; the warm builds the base
        panel._start_fetch(("sat",), str(p), box, False)
        assert not _view_fetches(started), "a fetch went out over a short base"
        assert panel._prewarm is not None, "nothing is building the base"
        assert "base tiles" in panel.status.text()
        # a stale bundle: the fetch goes out, but with no box
        panel._start_fetch(("sat",), str(p), box, True)
        fetches = _view_fetches(started)
        assert fetches, "the stale bundle was never refetched"
        assert "--focus" not in fetches[-1], "the view sharpened over a short base"
        panel._proc = None
        # the warm closing the base level owes a refetch -- if it built
        # anything
        panel.base_warmed(3)
        assert panel._base_due
        panel._base_due = False
        panel.base_warmed(0)
        assert not panel._base_due, "a warm that built nothing owed a refetch"
        # ...but a base that three sweeps could not complete stops holding
        # the view hostage (BASE_WARM_GIVEUP)
        assert not panel._base_complete()
        panel.base_warmed(0)
        assert panel._base_complete(), "the hold never released"
        assert panel._base_due
        panel._base_warms, panel._base_due = 0, False
        assert not panel._base_complete()
        # the base complete: the same view now earns its sharpening pass
        panel._base_have = 18
        assert panel._whole_image_up()
        panel._start_fetch(("sat",), str(p), box, True)
        assert "--focus" in _view_fetches(started)[-1]
        # ...and the census rides the bundle in
        panel._note_base({"sat": {"base": {"want": 18, "have": 11}}})
        assert (panel._base_want, panel._base_have) == (18, 11)
        assert not panel._base_complete()
        panel._note_base({"sat": {}})          # an older builder: nothing owed
        assert panel._base_complete()
    finally:
        panel._stop_prewarm()
        panel._ready = False
        panel._proc = None
        _blank_page(panel)


def test_a_tile_needs_only_the_birds_the_merge_would_draw(sm):
    """The feather decides which birds a tile is missing, not the disk
    extent. The fake Meteosat's disk reaches 79W; a tile at 120W-60W is
    GOES-19's alone under the merge (the Meteosat sits 60+ degrees from
    nadir there, far behind), so a tile without it is whole -- while a
    tile at 60W-0 needs both."""
    z = GO.WORLD_BASE_LEVEL
    both = ["goes-19", "meteosat-0deg"]
    assert GO._birds_needed(GO._focus_tile_box(z, 1, 1), both) == ["goes-19"]
    assert sorted(GO._birds_needed(GO._focus_tile_box(z, 2, 1), both)) == both
    assert GO._birds_needed(GO._focus_tile_box(z, 5, 1), both) == []
    assert GO._birds_needed(GO._focus_tile_box(z, 2, 1), []) == []


def test_a_sandwich_sheet_carries_its_numbers_at_half_resolution(sm):
    """The colorbar's hover marker reads the temperature under the cursor
    off a `val` layer riding each satellite sheet, never off the picture:
    the IR table repeats its colours and the sheet is a lossy photograph.
    Evan, 2026-09-28, choosing the cost: "do the half resolution one" --
    every second pixel each way, as GVAR counts, the ones the tint was
    drawn from. GeoColor has no single number behind it and carries none."""
    import base64
    import io
    from PIL import Image
    ext = [-150.0, 0.0, -40.0, 40.0]
    sheet, got, _st, _f, _cov = GO._imagery_mosaic(
        ext, 2.0, birds=["goes-19"], product="fb_sandwich")
    assert got == ["goes-19"]
    sh = GO._sheet(sheet, ext, "12:00 UTC", "s", photo=True)
    assert sh.get("val"), "the Sandwich sheet shipped no numbers"
    val = np.asarray(Image.open(io.BytesIO(base64.b64decode(sh["val"])))
                     .convert("LA"))
    h, w = sheet.shape[:2]
    assert val.shape[:2] == ((h + 1) // 2, (w + 1) // 2)
    # the fake's counts are a west-to-east ramp: read one back at -120 E
    x = int((-120.0 - ext[0]) * 2.0) // 2
    y = int((ext[3] - 0.0) * 2.0) // 2
    want = 60.0 + (-120.0 + 180.0) / 360.0 * 116.0
    assert val[y, x, 1] == 255
    assert abs(int(val[y, x, 0]) - want) <= 1.0, (val[y, x], want)
    # the page is told how to read them
    assert GO._product_has_values("fb_sandwich")
    geo, _g, _s, _f2, _c2 = GO._imagery_mosaic(ext, 2.0, birds=["goes-19"])
    assert "val" not in GO._sheet(geo, ext, "12:00 UTC", "s", photo=True)
