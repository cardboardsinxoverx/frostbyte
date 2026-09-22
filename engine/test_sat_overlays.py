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
    # The strike clock sits in the bottom-left corner; the cross is up here.
    ys, xs = np.where((a[:120] != bg).any(axis=2))
    assert abs(xs.mean() - 50) <= 4, xs.mean()      # 1/4 across from the west
    assert abs(ys.mean() - 50) <= 4, ys.mean()      # 1/4 down from the north


def test_frames_carry_the_products_strike_clock():
    """Earliest / mid / latest flash in the window, purple over red over
    yellow, bottom left -- the column sat.py's rendered product carries."""
    ext = [-100.0, -90.0, 30.0, 40.0]
    bg = 60
    img = SM._qimage_from_array(np.full((400, 600, 3), bg, np.uint8))
    SM.paint_glm_on_image(img, _glm([-97.5, -96.0], [37.5, 38.0], [10, 200]),
                          ext, NOW)
    ptr = img.bits(); ptr.setsize(img.sizeInBytes())
    a = np.frombuffer(ptr, np.uint8).reshape(400, img.bytesPerLine() // 3, 3)[:, :600]
    corner = a[300:, :200].reshape(-1, 3).astype(int)
    yellow = ((corner[:, 0] > 200) & (corner[:, 1] > 180) & (corner[:, 2] < 80)).sum()
    purple = ((corner[:, 0] > 100) & (corner[:, 1] < 60) & (corner[:, 2] > 180)).sum()
    assert yellow > 20 and purple > 20, (yellow, purple)


def test_thinning_merges_marks_not_the_count_or_the_clock(monkeypatch):
    """An eyewall stacks flashes in one cell and the overlay draws one cross
    for them -- but the caption's "+N GLM flashes" is the lightning, and the
    clock's purple row is the window's EARLIEST flash, which is exactly the
    one a newer strike in its cell displaces."""
    ext = [-100.0, -90.0, 30.0, 40.0]
    img = SM._qimage_from_array(np.full((400, 600, 3), 60, np.uint8))
    seen = []
    monkeypatch.setattr(SM, "_paint_glm_times",
                        lambda painter, w, h, t, **kw: seen.append(t))
    n = SM.paint_glm_on_image(
        img, _glm([-97.50, -97.51, -97.52], [37.5, 37.5, 37.51], [10, 100, 200]),
        ext, NOW)
    assert n == 3, "the caption counted crosses, not flashes"
    first = (NOW - dt.timedelta(seconds=200)).replace(tzinfo=None)
    assert seen and len(seen[0]) == 3
    assert np.asarray(seen[0]).min() == np.datetime64(first, "ns"), \
        "the strike clock lost the window's earliest flash to thinning"


def test_the_strike_clock_stands_on_the_data_bar():
    """The live panel lays its black data bar over the drape's foot (a scene
    item, not pixels), and the clock painted 1.2% up from the bottom sat
    under it: the newest row gone, the middle one cut in half, and the
    latitudes down the left margin printed through the oldest. `floor_frac`
    and `left_frac` are the furniture's share, and the clock stays inside."""
    ext = [-100.0, -90.0, 30.0, 40.0]
    img = SM._qimage_from_array(np.full((400, 600, 3), 60, np.uint8))
    SM.paint_glm_on_image(img, _glm([-97.5, -96.0], [37.5, 38.0], [10, 200]),
                          ext, NOW, floor_frac=0.1, left_frac=0.1)
    ptr = img.bits(); ptr.setsize(img.sizeInBytes())
    a = np.frombuffer(ptr, np.uint8).reshape(400, img.bytesPerLine() // 3, 3)[:, :600]
    under = a[360:, :200].reshape(-1, 3).astype(int)
    assert (np.abs(under - 60).max(axis=1) > 30).sum() == 0
    gutter = a[250:, :60].reshape(-1, 3).astype(int)    # the latitude column
    assert (np.abs(gutter - 60).max(axis=1) > 30).sum() == 0
    above = a[250:360, :200].reshape(-1, 3).astype(int)
    yellow = ((above[:, 0] > 200) & (above[:, 1] > 180) & (above[:, 2] < 80)).sum()
    assert yellow > 20, yellow


def _fake_granule(tmp_path, lon, lat, secs, flags):
    """A GLM L2 LCFA granule's three flash variables, packed the way NOAA
    packs them: the time offset an UNSIGNED int16 with scale and offset."""
    import h5py
    fp = tmp_path / "g.nc"
    sf, off = 0.00038148, -5.0
    with h5py.File(fp, "w") as f:
        f["flash_lon"] = np.asarray(lon, np.float32)
        f["flash_lat"] = np.asarray(lat, np.float32)
        packed = np.round((np.asarray(secs) - off) / sf).astype(np.uint16)
        v = f.create_dataset("flash_time_offset_of_first_event",
                             data=packed.view(np.int16))
        v.attrs["scale_factor"] = np.array([sf], np.float32)
        v.attrs["add_offset"] = np.array([off], np.float32)
        v.attrs["_Unsigned"] = np.bytes_(b"true")
        v.attrs["units"] = np.bytes_(b"seconds since 2026-09-21 17:31:20.000")
        q = f.create_dataset("flash_quality_flag",
                             data=np.asarray(flags, np.int16))
        q.attrs["_Unsigned"] = np.bytes_(b"true")
    return fp.read_bytes()


def test_the_fast_reader_decodes_a_packed_granule(tmp_path):
    """h5py in place of xarray (150 ms a granule, under the GIL) has to do the
    CF decoding by hand: unsigned packed seconds past the granule start, and
    the quality flag dropping the bad flashes."""
    raw = _fake_granule(tmp_path, [-97.0, -96.0, -95.0], [30.0, 31.0, 32.0],
                        [1.0, 12.5, 18.0], [0, 1, 0])
    lo, la, tt = SM._glm_parse_h5py(raw)
    assert list(lo) == [-97.0, -95.0] and list(la) == [30.0, 32.0]
    base = np.datetime64("2026-09-21T17:31:20", "ns")
    got = (tt - base) / np.timedelta64(1, "s")
    assert np.allclose(got, [1.0, 18.0], atol=0.001), got


def test_a_granule_is_read_off_the_network_once(tmp_path, monkeypatch):
    """Granules never change once published, and every build used to re-read
    the whole loop's worth: the lightning switch took a minute or two every
    time. The second read comes off disk."""
    raw = _fake_granule(tmp_path, [-97.0], [30.0], [1.0], [0])
    monkeypatch.setattr(SM, "_GLM_DISK", str(tmp_path / "glm"))
    calls = []

    class _Resp:
        status_code, content = 200, raw

    class _Sess:
        def get(self, url, timeout=None):
            calls.append(url)
            return _Resp()

    monkeypatch.setattr(SM, "_glm_session", lambda: _Sess())
    url = "s3://noaa-goes19/GLM-L2-LCFA/2026/264/17/OR_GLM-L2-LCFA_G19_s20262641731200_e_c.nc"
    a = SM._glm_granule_flashes(url)
    b = SM._glm_granule_flashes(url)
    assert len(calls) == 1
    assert calls[0].startswith("https://noaa-goes19.s3.amazonaws.com/")
    assert np.allclose(a[0], b[0]) and np.array_equal(a[2], b[2])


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


# --- a loop's worth of lightning, not a frame's ----------------------------
# The flashes used to be ONE 300 s pull ending at the newest frame, handed to
# every frame in the loop — and paint_glm_on_image draws only what fell in the
# window ending at the frame it is drawing. So a 48-frame animation played four
# hours of cloud with lightning on the last picture and nowhere else.
def _loop_times(n, step_min=5, end=NOW):
    return [end - dt.timedelta(minutes=step_min * (n - 1 - i)) for i in range(n)]


def test_a_shallow_loop_keeps_the_products_own_window():
    """Twelve frames is the default depth, and it costs few enough granules
    that nothing has to be given up: the live map and the rendered product
    draw the same 300 s of strikes."""
    assert SM.glm_window_for(_loop_times(12)) == SM.GLM_PANEL_WINDOW_S
    assert SM.glm_window_for(_loop_times(1)) == SM.GLM_PANEL_WINDOW_S


def test_the_window_narrows_as_the_loop_deepens_and_then_stops():
    """GLM granules are 20 s each, so full coverage of a deep loop is hundreds
    of them. The window gives way before the coverage does — a minute of
    strikes on EVERY frame beats five minutes on one — and it stops narrowing
    at the floor rather than thinning away to nothing."""
    w24 = SM.glm_window_for(_loop_times(24))
    w48 = SM.glm_window_for(_loop_times(48))
    assert SM.GLM_PANEL_WINDOW_S > w24 > w48 >= SM.GLM_PANEL_MIN_WINDOW_S
    assert SM.glm_window_for(_loop_times(96)) == SM.GLM_PANEL_MIN_WINDOW_S
    # and the budget is honoured on the way down
    assert 24 * w24 / 20.0 <= SM.GLM_PANEL_GRANULES * 1.05


def test_every_frame_of_a_loop_is_fetched_for(monkeypatch):
    """The regression itself: the granules pulled have to reach the OLDEST
    frame, not sit in the window ending at the newest one."""
    times = _loop_times(24)
    asked = {}

    def _listing(name, t0, t1):
        asked["start"], asked["end"] = t0, t1
        # every granule the span covers, at the real 20 s cadence
        out, t = [], t0
        while t <= t1:
            out.append("s3://b/OR_GLM-L2-LCFA_G19_s%s0_e_c.nc"
                       % t.strftime("%Y%j%H%M%S"))
            t += dt.timedelta(seconds=20)
        return out

    got = {}
    monkeypatch.setattr(SM, "_load_glm_granules",
                        lambda urls, extent=None, keep_going=None:
                        got.update(urls=list(urls)) or {"lon": [], "lat": [],
                                                        "time": []})
    monkeypatch.setattr(SM, "_glm_list_span", _listing)

    flashes, win = SM.fetch_glm_flashes_loop("GOES-East (GOES-19)", times)
    assert flashes is not None
    # the listing reaches the oldest frame...
    assert asked["end"] == times[-1]
    assert asked["start"] <= times[0] - dt.timedelta(seconds=win)
    # ...and every frame has granules of its own inside its window
    starts = sorted(SM._glm_granule_start(u) for u in got["urls"])
    for t in times:
        assert any(t - dt.timedelta(seconds=win + 20) <= s <= t
                   for s in starts), f"no GLM granule for the frame at {t}"


def test_the_gaps_between_frames_are_not_downloaded(monkeypatch):
    """A loop stepping five minutes with a one-minute window touches a fifth
    of its span; reading the rest is four times the download for flashes no
    frame draws."""
    times = _loop_times(48)                     # window is at the floor here

    def _listing(name, t0, t1):
        out, t = [], t0
        while t <= t1:
            out.append("s3://b/OR_GLM-L2-LCFA_G19_s%s0_e_c.nc"
                       % t.strftime("%Y%j%H%M%S"))
            t += dt.timedelta(seconds=20)
        return out

    got = {}
    monkeypatch.setattr(SM, "_load_glm_granules",
                        lambda urls, extent=None, keep_going=None:
                        got.update(n=len(urls)) or None)
    monkeypatch.setattr(SM, "_glm_list_span", _listing)
    SM.fetch_glm_flashes_loop("GOES-East (GOES-19)", times)
    whole_span = (times[-1] - times[0]).total_seconds() / 20.0
    assert got["n"] < whole_span / 2, got["n"]
    assert got["n"] <= SM.GLM_PANEL_GRANULES * 1.2


def test_a_bird_with_no_lightning_mapper_still_reports_a_window():
    """The caption needs the number whether or not there were flashes to draw."""
    flashes, win = SM.fetch_glm_flashes_loop("Himawari-9", _loop_times(24))
    assert flashes is None and win > 0


def test_the_granule_stamp_is_read_the_way_sat_writes_it():
    assert SM._glm_granule_start(
        "s3://b/OR_GLM-L2-LCFA_G19_s20262440600000_e_c.nc") == dt.datetime(
            2026, 9, 1, 6, 0, tzinfo=dt.timezone.utc)
    assert SM._glm_granule_start("nonsense.nc") is None


# --- echoes that track the loop -------------------------------------------
def test_the_sweeps_are_chosen_nearest_the_frames_own_times(monkeypatch):
    """The mosaics publish every two minutes, so the newest dozen reach back
    twenty-four minutes. Under a four-hour satellite loop that is the same
    recent echo field on every frame — radar that is not moving."""
    import radar_mrms as RM

    base = dt.datetime(2026, 9, 1, 4, 0, tzinfo=dt.timezone.utc)
    names = ["MRMS_MergedReflectivityQCComposite_00.50_%s.grib2.gz"
             % (base + dt.timedelta(minutes=2 * i)).strftime("%Y%m%d-%H%M%S")
             for i in range(61)]           # 04:00 -> 06:00, every 2 minutes

    class _R:
        text = " ".join(names)

        def raise_for_status(self):
            pass

    monkeypatch.setattr(RM.requests, "get", lambda *a, **k: _R())
    frames = _loop_times(24)                            # 04:05 -> 06:00
    got = RM.mrms_files_near("MergedReflectivityQCComposite", frames, "")
    stamps = [RM._parse_valid_time(n) for _u, n in got]
    assert stamps == sorted(stamps), "sweeps came back out of order"
    assert stamps[0] <= frames[0] + dt.timedelta(minutes=2)
    assert stamps[-1] >= frames[-1] - dt.timedelta(minutes=2)
    for f in frames:
        assert min(abs((s - f).total_seconds()) for s in stamps) <= 120


def test_a_capped_sweep_set_is_thinned_across_the_loop_not_off_its_end(monkeypatch):
    """Each scan is a download and a ~98 MB decode, so the count is capped —
    but a cap taken off the old end would put the whole loop back where it
    started, with echoes bunched at the newest frames."""
    import radar_mrms as RM

    base = dt.datetime(2026, 9, 1, 2, 0, tzinfo=dt.timezone.utc)
    names = ["MRMS_MergedReflectivityQCComposite_00.50_%s.grib2.gz"
             % (base + dt.timedelta(minutes=2 * i)).strftime("%Y%m%d-%H%M%S")
             for i in range(121)]                       # 02:00 -> 06:00

    class _R:
        text = " ".join(names)

        def raise_for_status(self):
            pass

    monkeypatch.setattr(RM.requests, "get", lambda *a, **k: _R())
    frames = _loop_times(48)                            # 02:05 -> 06:00
    got = RM.mrms_files_near("MergedReflectivityQCComposite", frames, "", limit=12)
    stamps = [RM._parse_valid_time(n) for _u, n in got]
    assert len(stamps) <= 12
    assert stamps[0] <= frames[0] + dt.timedelta(minutes=4), stamps[0]
    assert stamps[-1] >= frames[-1] - dt.timedelta(minutes=4), stamps[-1]


def test_an_empty_time_list_is_not_a_listing(monkeypatch):
    import radar_mrms as RM
    monkeypatch.setattr(RM.requests, "get", lambda *a, **k: 1 / 0)
    assert RM.mrms_files_near("MergedReflectivityQCComposite", [], "") == []
