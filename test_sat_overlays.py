"""GLM flashes and MRMS echoes on the LIVE satellite map, not just the render.

The card's two switches used to reach only the product Generate wrote. sat.py
drew lightning and echoes into the file; the map directly under the switch went
on showing bare imagery, so the thing you toggled and the thing you were
looking at disagreed until you paid for a render to find out what you had asked
for.

Offline by design: every fetch here is stubbed or synthetic. The rules being
pinned are about windowing, projection, time-matching and colour — none of them
need GOES to be reachable, and a test that did would be a coin flip on the
network.
"""
import datetime as dt

import numpy as np
import pytest
from PyQt6.QtWidgets import QApplication

import sector_map as SM

app = QApplication.instance() or QApplication(["frostbyte-tests"])

NOW = dt.datetime(2026, 9, 1, 6, 0, tzinfo=dt.timezone.utc)


def _glm(lons, lats, ages_s):
    """A flash set `ages_s` seconds before NOW."""
    t = np.array([np.datetime64(
        (NOW - dt.timedelta(seconds=float(a))).replace(tzinfo=None), "ns")
        for a in ages_s])
    return {"lon": np.asarray(lons, float), "lat": np.asarray(lats, float),
            "time": t, "end": np.datetime64(NOW.replace(tzinfo=None), "ns"),
            "window": SM.GLM_PANEL_WINDOW_S}


def _painted(img, bg):
    ptr = img.bits(); ptr.setsize(img.sizeInBytes())
    a = np.frombuffer(ptr, np.uint8).reshape(
        img.height(), img.bytesPerLine() // 3, 3)[:, :img.width()]
    return int((a != bg).any(axis=2).sum())


# --- which birds even have a Lightning Mapper -----------------------------
def test_the_cards_bird_label_reaches_the_glm_helpers():
    """sat.py tests `"goes" in satellite_name` CASE-SENSITIVELY. The card's
    label is "GOES-East (GOES-19)", which fails that outright — the helper
    logs "GLM is only available for GOES satellites" and returns an empty
    list, so the overlay came up permanently, silently empty."""
    assert SM._glm_bird_name("GOES-East (GOES-19)") == "goes_east"
    assert SM._glm_bird_name("GOES-West (GOES-18)") == "goes_west"
    # ...and the name handed on must pass sat.py's own test.
    for label in ("GOES-East (GOES-19)", "GOES-West (GOES-18)"):
        assert "goes" in SM._glm_bird_name(label)


def test_a_bird_with_no_lightning_mapper_is_refused():
    """Himawari and the Meteosats carry no GLM at all, and a two-disk
    composite names no single instrument to ask."""
    for label in ("Himawari-9", "Meteosat-9 (IODC)", "Meteosat-0 prime",
                  "GOES East+West composite", ""):
        assert SM._glm_bird_name(label) is None
    assert SM.fetch_glm_flashes("Himawari-9", NOW) is None


# --- the flash overlay -----------------------------------------------------
def test_only_flashes_inside_the_window_are_drawn():
    """A flash older than the window belongs to a frame that is not this one."""
    ext = [-100.0, -90.0, 30.0, 36.0]
    inside = SM.GLM_PANEL_WINDOW_S - 10
    outside = SM.GLM_PANEL_WINDOW_S + 60
    img = SM._qimage_from_array(np.full((200, 300, 3), 60, np.uint8))
    n = SM.paint_glm_on_image(img, _glm([-95, -94], [33, 33], [inside, outside]),
                              ext, NOW)
    assert n == 1


def test_flashes_outside_the_frame_are_dropped():
    """GLM comes back for the whole disk; a sector map draws its own corner."""
    ext = [-100.0, -90.0, 30.0, 36.0]
    img = SM._qimage_from_array(np.full((200, 300, 3), 60, np.uint8))
    n = SM.paint_glm_on_image(
        img, _glm([-95, -20, -95], [33, 5, 80], [10, 10, 10]), ext, NOW)
    assert n == 1, "a flash off the sector was drawn onto it"


def test_a_flash_lands_where_its_lon_lat_says():
    """Row 0 is north and the grid is linear in lon/lat — the same convention
    resample_rgba_to_extent uses, or the echoes and the flashes would disagree
    about where the map is."""
    ext = [-100.0, -90.0, 30.0, 40.0]
    bg = 60
    img = SM._qimage_from_array(np.full((200, 200, 3), bg, np.uint8))
    SM.paint_glm_on_image(img, _glm([-97.5], [37.5], [10]), ext, NOW)
    ptr = img.bits(); ptr.setsize(img.sizeInBytes())
    a = np.frombuffer(ptr, np.uint8).reshape(200, img.bytesPerLine() // 3, 3)[:, :200]
    ys, xs = np.where((a != bg).any(axis=2))
    assert abs(xs.mean() - 50) <= 4, xs.mean()      # 1/4 across from the west
    assert abs(ys.mean() - 50) <= 4, ys.mean()      # 1/4 down from the north


def test_no_flashes_is_not_a_failure():
    """Most frames of most sectors have no lightning in them."""
    img = SM._qimage_from_array(np.full((60, 60, 3), 60, np.uint8))
    assert SM.paint_glm_on_image(img, None, [-100, -90, 30, 36], NOW) == 0
    assert SM.paint_glm_on_image(img, _glm([], [], []),
                                 [-100, -90, 30, 36], NOW) == 0
    assert _painted(img, 60) == 0


def test_the_age_ramp_is_the_products_ramp():
    """A flash on the live map and the same flash in the file Generate writes
    must not be two different colours — purple oldest, red mid, yellow newest."""
    assert SM._glm_color(0.0) == (0x8B, 0x00, 0xFF)
    assert SM._glm_color(0.5) == (0xFF, 0x20, 0x20)
    assert SM._glm_color(1.0) == (0xFF, 0xE6, 0x00)
    # and it is monotonic between the stops, not a step
    assert SM._glm_color(0.0) != SM._glm_color(0.25) != SM._glm_color(0.5)


# --- the radar overlay -----------------------------------------------------
def test_the_composite_respects_alpha():
    base = np.full((4, 4, 3), 100, np.uint8)
    over = np.zeros((4, 4, 4), np.uint8)
    over[:, :, 0] = 200                       # red, fully transparent so far
    assert (SM._alpha_over(base, over) == 100).all(), "transparent overlay painted"
    over[:, :, 3] = 255
    out = SM._alpha_over(base, over)
    assert out[0, 0, 0] == 200 and out[0, 0, 1] == 0
    over[:, :, 3] = 128                       # half
    out = SM._alpha_over(base, over)
    assert 145 <= int(out[0, 0, 0]) <= 155


def test_a_mismatched_overlay_is_ignored_not_crashed():
    base = np.full((4, 4, 3), 100, np.uint8)
    assert (SM._alpha_over(base, None) == 100).all()
    assert (SM._alpha_over(base, np.zeros((8, 8, 4), np.uint8)) == 100).all()
    assert (SM._alpha_over(base, np.zeros((4, 4, 3), np.uint8)) == 100).all()


def test_each_frame_takes_the_sweep_nearest_its_own_time():
    """A loop carrying one instant of echoes frozen over an hour of moving
    cloud tops reads as a storm that stopped raining."""
    sweeps = [(NOW - dt.timedelta(minutes=m), np.full((2, 2, 4), m, np.uint8))
              for m in (20, 10, 0)]
    for want_min, expect in ((0, 0), (4, 0), (9, 10), (18, 20)):
        got = SM.nearest_overlay(sweeps, NOW - dt.timedelta(minutes=want_min))
        assert got[0, 0, 0] == expect, (want_min, got[0, 0, 0])


def test_a_frame_with_no_readable_time_takes_the_newest():
    sweeps = [(NOW - dt.timedelta(minutes=20), np.full((2, 2, 4), 20, np.uint8)),
              (NOW, np.full((2, 2, 4), 0, np.uint8))]
    assert SM.nearest_overlay(sweeps, None)[0, 0, 0] == 0
    assert SM.nearest_overlay([], NOW) is None


def test_a_frames_timestamp_round_trips():
    assert SM._ts_to_dt("2026-09-01 06:00 UTC") == NOW
    assert SM._ts_to_dt("2026-09-01 06:00") == NOW
    assert SM._ts_to_dt("not a time") is None


def test_mrms_declines_outside_its_mosaics():
    """MRMS is a US product. A Himawari sector over the Pacific must come back
    with no echoes rather than an error where the weather should be."""
    assert SM.fetch_mrms_overlay([120.0, 150.0, 20.0, 45.0], 64, 64, 1) == []


# --- the switches reach the map -------------------------------------------
def _panel():
    sats = SM.load_gui_satellites()
    bird = next(b for b in sats if "East" in b)
    p = SM.SatSectorMapPanel(None, sats, bird)
    p._live = True
    p._pend.clear()
    for n in ("_start_imagery", "_refresh_imagery", "_start_meso_fetch"):
        setattr(p, n, lambda *a, **k: None)
    return p


_kept = []


def test_the_overlays_start_off():
    """They cost a fetch each, and nothing but the GUI card has a switch."""
    assert SM.SatSectorMapDialog._overlay_glm is False
    assert SM.SatSectorMapDialog._overlay_radar is False


def test_set_overlays_reports_whether_anything_moved():
    """sync() uses the answer to decide whether this is the change that has to
    refetch — an overlay is baked into the frames, so there is no cheaper way
    to add or remove one than to draw them again."""
    p = _panel(); _kept.append(p)
    assert p.set_overlays(glm=True, radar=False) is True
    assert p._overlay_glm is True and p._overlay_radar is False
    assert p.set_overlays(glm=True) is False, "reported a change that was not one"
    assert p.set_overlays(radar=True) is True
    assert p.set_overlays() is False


def test_the_overlays_are_part_of_what_is_showing():
    """They belong in the fetch key: flipping one has to refetch rather than
    leave the last bare frame up, and the still cache must not answer an
    overlaid request with the plain frame it stored earlier."""
    p = _panel(); _kept.append(p)
    seen = []
    p._refresh_imagery = lambda *a, **k: seen.append(
        (p._overlay_glm, p._overlay_radar))
    p.set_overlays(glm=True, radar=True)
    p._refresh_imagery()
    assert seen == [(True, True)]
    import inspect
    src = inspect.getsource(SM.SatSectorMapDialog._refresh_imagery)
    assert "glm_on, radar_on)" in src, "overlays are not in the fetch key"
