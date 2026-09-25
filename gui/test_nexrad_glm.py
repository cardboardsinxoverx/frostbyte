"""GLM lightning on the NEXRAD pane (fb_nexrad_glm).

Evan, 2026-09-24: "is it possible to show GLM strikes in the NEXRAD radar".
The satellite map has carried them since the products did; the radar pane
now lays them on live, the way it lays on warning boxes and towns -- placed
by the geo each overlay frame carries (radar_nexrad._frame_geo), painted at
their own size (fb_nexrad_view), behind the rail's Lightning switch.

No network: the pool is built by hand.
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
import datetime as dt
import os

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtGui import QColor, QImage                          # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

import fb_nexrad_glm as G                                       # noqa: E402
import fb_nexrad_view as nv                                     # noqa: E402
import nexrad_overlay as no                                     # noqa: E402

KHTX = (34.9306, -86.0833)
T = dt.datetime(2026, 9, 24, 17, 0, tzinfo=dt.timezone.utc)


def _geo_and_truth():
    """A real laid-out aeqd axes, its _frame_geo, and where cartopy puts
    a few places on it."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    import radar_nexrad as rn
    lat, lon = KHTX
    proj = ccrs.AzimuthalEquidistant(central_longitude=lon,
                                     central_latitude=lat)
    fig = plt.figure(figsize=(6, 4), dpi=100)
    ax = fig.add_axes([0, 0.06, 1, 0.94], projection=proj)
    ax.set_xlim(-450e3, 450e3)
    ax.set_ylim(-340e3, 300e3)
    fig.canvas.draw()
    ov = no.Collector(fig, ax)
    geo = rn._frame_geo(ov, ax)
    pts = np.array([[lon, lat], [-85.31, 35.05], [-84.39, 33.75],
                    [-87.5, 36.2]])
    xy = proj.transform_points(ccrs.PlateCarree(), pts[:, 0], pts[:, 1])
    d = ax.transData.transform(xy[:, :2])
    truth = np.c_[d[:, 0], ov.H - d[:, 1]]
    size = (int(round(ov.W)), int(round(ov.H)))
    plt.close(fig)
    return geo, pts, truth, size


@pytest.fixture(scope="module")
def placed():
    return _geo_and_truth()


def _pool(lons, lats, times):
    return {"lon": np.asarray(lons, float), "lat": np.asarray(lats, float),
            "time": np.asarray(times, "datetime64[ns]"), "bird": "goes-east"}


def test_a_flash_lands_where_cartopy_puts_its_ground(placed):
    geo, pts, truth, _size = placed
    assert geo and geo["site"] == pytest.approx(list(KHTX))
    when = np.datetime64("2026-09-24T16:58:00", "ns")
    g = G.frame_flashes(_pool(pts[:, 0], pts[:, 1], [when] * len(pts)),
                        geo, T)
    assert g is not None
    assert np.abs(np.c_[g["x"], g["y"]] - truth).max() < 1e-6


def test_a_frame_wears_only_its_own_five_minutes(placed):
    geo, pts, _t, _s = placed
    lon, lat = pts[1]
    times = ["2026-09-24T16:54:00", "2026-09-24T16:55:30",
             "2026-09-24T16:59:58", "2026-09-24T17:00:30"]
    g = G.frame_flashes(_pool([lon] * 4, [lat] * 4, times), geo, T)
    # 16:54 is past the window, 17:00:30 is after the scan.
    assert len(g["x"]) == 2
    assert g["rec"].min() < 0.2 and g["rec"].max() > 0.95
    assert G.frame_flashes(_pool([lon], [lat], ["2026-09-24T16:40:00"]),
                           geo, T) is None


def test_each_site_asks_the_bird_that_sees_it():
    assert G.bird_for(*KHTX) == "goes-east"
    assert G.bird_for(18.12, -66.08) == "goes-east"         # TJUA
    assert G.bird_for(47.68, -117.63) == "goes-west"        # KOTX
    assert G.bird_for(21.89, -159.55) == "goes-west"        # PHKI
    # Past GLM's reach: no loop's worth of granules spent on nothing.
    assert G.bird_for(61.15, -150.0) is None                # Anchorage
    assert G.bird_for(13.45, 144.81) is None                # Guam
    assert G.bird_for(37.21, 127.29) is None                # Korea


def test_the_cache_slot_says_the_frame_carries_its_geo():
    import radar_nexrad as rn
    p = rn.panel_frame_path("KHTX", "N0B", T, True, overlay=True,
                            vector_map=True)
    assert p.endswith("_ovmg.png")


def _frame_on_disk(tmp_path, geo, size):
    frame = str(tmp_path / "f.png")
    img = QImage(size[0], size[1], QImage.Format.Format_RGB32)
    img.fill(QColor("#000000"))
    assert img.save(frame)
    no.write({"v": no.VERSION, "size": list(size), "dpi": 2 * nv.SCREEN_DPI,
              "polys": [], "lines": [], "dots": [], "icons": [], "labels": [],
              "pins": [], "key": None, "bar": None, "geo": geo}, frame)
    return frame


def _lit(img, x, y, r=3):
    for dx in range(-r, r + 1):
        for dy in range(-r, r + 1):
            c = img.pixelColor(x + dx, y + dy)
            if c.red() > 150 and c.green() > 150 and c.blue() < 90:
                return True                           # the newest: yellow
    return False


def test_the_pane_paints_the_flashes_and_the_strike_clock(placed, tmp_path):
    geo, pts, truth, size = placed
    frame = _frame_on_disk(tmp_path, geo, size)
    ov = nv.Overlay.for_frame(frame)
    assert ov.geo == geo
    g = G.frame_flashes(_pool([pts[1][0]], [pts[1][1]],
                              ["2026-09-24T16:59:59"]), geo, T)
    base = nv.load_base(frame)
    w, h = nv.natural_size(frame)
    k = w / size[0]
    lit = nv.compose([(0, 0, w, h, base, ov, (1.0, 0.5, 0.5), True, g)],
                     (w, h))
    dark = nv.compose([(0, 0, w, h, base, ov, (1.0, 0.5, 0.5), True)],
                      (w, h))
    x, y = int(round(truth[1][0] * k)), int(round(truth[1][1] * k))
    assert _lit(lit, x, y) and not _lit(dark, x, y)
    # The clock: yellow type at the foot, left, where there was none.
    foot = [(i, j) for i in range(4, w // 2, 2) for j in range(h - 40, h - 2)
            if _lit(lit, i, j, 0)]
    assert foot and not any(_lit(dark, i, j, 0) for i, j in foot[:50])


def test_the_switch_lays_lightning_on_and_takes_it_off(placed, tmp_path):
    from frostbyte_gui import NexradSiteViewer
    geo, pts, _t, size = placed
    frame = _frame_on_disk(tmp_path, geo, size)
    v = NexradSiteViewer()
    try:
        v.add_frames([(T.isoformat(), frame)])
        assert v._img.glm() is None
        v._glm_on = True                # as set_glm, without the fetch
        v._glm_pool = _pool([pts[1][0]], [pts[1][1]],
                            ["2026-09-24T16:59:59"])
        v._glm_repaint()
        assert v._img.glm() is not None and len(v._img.glm()["x"]) == 1
        plan = v.export_plan()
        assert plan["frames"][0]["cells"][0]["glm"] is not None
        v.set_glm(False)
        assert v._img.glm() is None
        assert v.export_plan()["frames"][0]["cells"][0]["glm"] is None
    finally:
        v._glm_timer.stop()
        v._auto_timer.stop()
        v.stop_playback()


def test_a_site_outside_coverage_says_so_rather_than_fetching(tmp_path):
    from frostbyte_gui import NexradSiteViewer
    geo = {"proj4": "+proj=aeqd +lat_0=61.15 +lon_0=-150 +ellps=WGS84",
           "site": [61.15, -150.0], "a": [300.0, 0.001, 300.0, -0.001],
           "ll": [-156.0, -144.0, 58.0, 64.0]}
    frame = _frame_on_disk(tmp_path, geo, (600, 600))
    v = NexradSiteViewer()
    try:
        v.add_frames([(T.isoformat(), frame)])
        v.set_glm(True)
        assert not v._glm_busy
        assert "outside" in v._glm_note.text()
    finally:
        v.set_glm(False)
        v._auto_timer.stop()
