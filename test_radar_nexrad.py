"""The NEXRAD dual-pol browser's render side: the COD product menu, the
colortables, the VAD parser and the fetch windowing — everything that can be
pinned without a wire — and the launcher's end of the panel lane: how the
pane reads PANEL_* lines, and what ⤓ Save writes."""
import contextlib
import os
import time
import types
import zipfile
import datetime as _dt

import pytest

import radar_nexrad as rn
import nexrad_sites


# --- the menu is COD's menu -------------------------------------------------
def test_product_menu_is_the_cod_table():
    """Read live off weather.cod.edu/satrad/nexrad (table#prodSelect,
    2026-09-07). If COD renames a code this pin goes stale together with the
    THREDDS directory it names — update both.

    One deliberate departure: Storm Total is DTA, not COD's DSP. The legacy
    DSP is absent from the feed at most sites between storms; DTA is always
    there (Evan, 2026-09-16)."""
    assert rn.PRODUCT_MENU == (
        ("Base Reflectivity", (("N0B", "1"), ("N1B", "2"), ("N2B", "3"), ("N3B", "4"))),
        ("Base Velocity", (("N0G", "1"), ("N1G", "2"), ("N2U", "3"), ("N3U", "4"))),
        ("Storm Relative Mean Velocity", (("N0S", "1"),)),
        ("Differential Reflectivity", (("N0X", "1"), ("N1X", "2"), ("N2X", "3"), ("N3X", "4"))),
        ("Correlation Coefficient", (("N0C", "1"), ("N1C", "2"), ("N2C", "3"), ("N3C", "4"))),
        ("Specific Differential Phase", (("N0K", "1"), ("N1K", "2"), ("N2K", "3"), ("N3K", "4"))),
        ("Precipitation", (("OHA", "1 hour"), ("DTA", "Storm Total"))),
        ("Other Products", (("DVL", "VIL"), ("EET", "Echo Tops"), ("NVW", "VWP"), ("HHC", "HHC"))),
    )
    assert rn.IMAGE_COUNTS == (6, 12, 24, 48, 96, 200)


def test_every_menu_code_has_a_product_entry_and_style():
    menu_codes = [c for _sec, entries in rn.PRODUCT_MENU for c, _ in entries]
    assert sorted(menu_codes) == sorted(rn.PRODUCTS)
    for code in menu_codes:
        style = rn.product_style(code)
        if style['key'] in ('vad', 'hhc'):
            assert style['cmap'] is None       # legend/wall, not a colorbar
        else:
            assert style['cmap'] is not None
            assert style['norm'] is not None


# --- colortables ------------------------------------------------------------
@pytest.mark.parametrize("bounds,colors", [
    (rn._REFL_BOUNDS, rn._REFL_COLORS),
    (rn._VEL_BOUNDS, rn._VEL_COLORS),
    (rn._ZDR_BOUNDS, rn._ZDR_COLORS),
    (rn._CC_BOUNDS, rn._CC_COLORS),
    (rn._KDP_BOUNDS, rn._KDP_COLORS),
    (rn._VIL_BOUNDS, rn._VIL_COLORS),
    (rn._EET_BOUNDS, rn._EET_COLORS),
])
def test_colortable_shapes(bounds, colors):
    """A BoundaryNorm needs exactly one color per bin, and bins that ascend —
    an off-by-one here shifts every color on the plate."""
    assert len(colors) == len(bounds) - 1
    assert all(b2 > b1 for b1, b2 in zip(bounds, bounds[1:]))


def test_velocity_ramp_turns_at_zero():
    """Inbound greens, outbound reds, the turn exactly at 0 kt — a velocity
    plate whose colors cross anywhere else misreads every couplet."""
    zero_bin = rn._VEL_BOUNDS.index(0.)
    for c in rn._VEL_COLORS[:zero_bin]:            # every inbound bin
        r, g = int(c[1:3], 16), int(c[3:5], 16)
        assert g >= r, c
    for c in rn._VEL_COLORS[zero_bin:]:            # every outbound bin
        r, g = int(c[1:3], 16), int(c[3:5], 16)
        assert r >= g, c


# --- the VAD parser ---------------------------------------------------------
_VAD_PAGE = (
    "                    VAD Algorithm Output  09/07/26  10:58\n"
    "    ALT      U       V       W    DIR   SPD   RMS     DIV     SRNG    ELEV\n"
    "   100ft    m/s     m/s    cm/s   deg   kts   kts    E-3/s     nm      deg\n"
    "    011    -5.7     5.7     NA    135   016   7.7      NA      5.67    0.5\n"
    "    018    -9.3     4.8     1.1   117   020   6.6   -0.0355   16.20    0.5\n"
    "    018    -9.0     4.9     NA    118   021   6.0      NA     16.31    0.9\n"
    "    120    -2.8    -1.7    50.9   060   006   1.8   -0.1755   16.20    6.4\n"
)


def test_vad_parser_reads_the_real_table_format():
    levels = rn.parse_vad_pages([_VAD_PAGE])
    alts = [alt for alt, _d, _s in levels]
    assert alts == [1.1, 1.8, 12.0]                 # kft, sorted, deduped
    assert levels[0][1:] == (135.0, 16.0)           # dir/spd straight off the row
    # The duplicated 1.8 kft altitude keeps the later report.
    assert levels[1][1:] == (118.0, 21.0)


def test_vad_parser_ignores_headers_and_junk():
    assert rn.parse_vad_pages(["no table here\n1234 not a row"]) == []
    assert rn.parse_vad_pages([]) == []
    assert rn.parse_vad_pages(None) == []


# --- frame layout -----------------------------------------------------------
def test_wwa_band_comes_out_of_the_map_not_the_margins():
    """Same contract radar_mrms.wwa_map_layout keeps: the hazard key's band is
    carved from the map's height, the top edge stays, and --no-wwa is the
    original geometry."""
    with_band, box = rn.nexrad_map_layout(True)
    without, none_box = rn.nexrad_map_layout(False)
    assert none_box is None
    assert without == list(rn.MAP_RECT)
    # Same top edge and width.
    assert abs((with_band[1] + with_band[3]) - (without[1] + without[3])) < 1e-9
    assert with_band[0] == without[0] and with_band[2] == without[2]
    # The key spans the map's own width, entirely inside the surrendered band.
    assert (box[0], box[2]) == (with_band[0], with_band[2])
    assert box[1] + box[3] <= with_band[1]


# --- fetch windowing --------------------------------------------------------
def test_recent_files_walk_back_days_and_keep_chronology(monkeypatch):
    """200 images span two calendar days; the walk-back must prepend the
    OLDER day so the tail stays oldest -> newest."""
    days = {}

    def fake_day(code, icao, day, timeout=30):
        return days.get(day, [])

    monkeypatch.setattr(rn, "_day_files", fake_day)
    today = _dt.datetime.now(_dt.timezone.utc).strftime('%Y%m%d')
    yday = (_dt.datetime.now(_dt.timezone.utc)
            - _dt.timedelta(days=1)).strftime('%Y%m%d')
    days[today] = [(f"t{i}", f"u-t{i}") for i in range(3)]
    days[yday] = [(f"y{i}", f"u-y{i}") for i in range(4)]

    got = rn.recent_nexrad_files('KLOT', 'N0B', 5)
    assert [f for f, _ in got] == ["y2", "y3", "t0", "t1", "t2"]
    # And a satisfied count never touches the older day.
    got = rn.recent_nexrad_files('KLOT', 'N0B', 2)
    assert [f for f, _ in got] == ["t1", "t2"]


def test_filename_valid_time():
    v = rn._parse_valid("Level3_LOT_N0B_20260907_1105.nids")
    assert v == _dt.datetime(2026, 9, 7, 11, 5, tzinfo=_dt.timezone.utc)
    assert rn._parse_valid("garbage.nids") is None


# --- the site catalog -------------------------------------------------------
def test_site_catalog_shape():
    assert len(nexrad_sites.SITES) == 158
    for icao in ("KLOT", "KFFC", "PGUA", "TJUA"):
        assert icao in nexrad_sites.SITES
    for icao, (name, _st, lat, lon) in nexrad_sites.SITES.items():
        assert len(icao) == 4 and icao.isupper()
        assert name
        assert -15 <= lat <= 72 and -180 <= lon <= 180


def test_site_resolution_however_written():
    assert nexrad_sites.resolve("klot") == "KLOT"
    assert nexrad_sites.resolve("LOT") == "KLOT"
    assert nexrad_sites.resolve("KLOT — Chicago, IL") == "KLOT"
    assert nexrad_sites.resolve("XXXX") is None
    assert nexrad_sites.resolve("") is None
    assert nexrad_sites.site3("KLOT") == "LOT"


# --- argv contract ----------------------------------------------------------
def test_main_refuses_unknown_site_and_product(capsys):
    with pytest.raises(SystemExit):
        rn.main(["KZZZ", "N0B"])
    with pytest.raises(SystemExit):
        rn.main(["KLOT", "Q9Q"])
    err = capsys.readouterr().err
    assert "Unknown" in err


def test_panel_cache_slots_key_on_the_warning_overlay(monkeypatch, tmp_path):
    """A scan with the WWA polygons baked on is a different picture from
    the same scan without them — flipping the switch must not replay the
    wrong cache slot.

    panel_dir() creates the slot's folder, so the cache root is pointed at
    tmp_path: the test leaves no empty panel/KLOT/N0B behind in a real
    cache. The root is deliberately not named "cache", because
    FROSTBYTE_CACHE takes any folder and the slots must follow it there."""
    import fb_paths
    cache = tmp_path / "fb-scratch"
    monkeypatch.setattr(fb_paths, "CACHE_DIR", str(cache))
    v = _dt.datetime(2026, 9, 7, 11, 5, tzinfo=_dt.timezone.utc)
    w = rn.panel_frame_path('KLOT', 'N0B', v, True)
    nw = rn.panel_frame_path('KLOT', 'N0B', v, False)
    assert w != nw
    assert os.path.basename(w) == "klot_n0b_20260907_1105_w.png"
    assert os.path.basename(nw) == "klot_n0b_20260907_1105_nw.png"
    # velocity drawn before the knots fix must never be replayed
    assert rn.panel_frame_path('KLOT', 'N0G', v, False).endswith("_nw_kt.png")
    # ...and the slots live in the CACHE, never the output tree.
    for slot in (w, nw):
        assert os.path.commonpath([slot, str(cache)]) == str(cache), slot
        assert os.path.isdir(os.path.dirname(slot))


def test_simple_is_the_default_style():
    """Evan: no banner, no anti-tamper background, maximize the radar —
    "just keep the bottom bar." So the plain picture is what a bare argv
    renders, and the broadcast plate is the one that must be asked for."""
    assert rn.STYLES == ("simple", "tv")
    import inspect
    for fn in (rn.render_ppi, rn.render_frame, rn.animate):
        assert inspect.signature(fn).parameters['style'].default == "simple"
    with pytest.raises(SystemExit):
        rn.main(["KLOT", "N0B", "--style", "fancy"])


def test_a_dictated_window_still_draws_its_range_rings(monkeypatch, tmp_path):
    """The panel always hands render_ppi a shared `view_km`, and that path
    once skipped setting the ring reach -- every frame of every product then
    died on the rings and the pane said "nothing came back"."""
    monkeypatch.setattr(rn, "read_level3", lambda p: {"kind": "empty"})
    out = tmp_path / "frame.png"
    rn.render_ppi("unused.nids", "KVWX", "N0B", str(out), wwa=False,
                  counties=False, view_km=230.0)
    assert out.exists() and out.stat().st_size > 0


# --- the panel lane: what waits on what --------------------------------------
def _panel_rig(monkeypatch, tmp_path, icao, scans, cached, download=None):
    """panel() with every wire and the renderer stubbed, recording one
    ordered event log: what it said, which scans it fetched, when it asked
    for warnings, and what it rendered with. `scans` are HHMM stamps, oldest
    first; `cached` the ones whose frame is already in the cache."""
    if not getattr(rn, "_HAVE_WWA", False):
        pytest.skip("wwa_overlay does not import in this env")
    events = []
    files = [(f"Level3_{icao[1:]}_N0B_20260917_{hhmm}.nids", f"u-{hhmm}")
             for hhmm in scans]
    monkeypatch.setattr(rn, "recent_nexrad_files", lambda i, c, n: files[-n:])
    monkeypatch.setattr(rn, "panel_dir", lambda i, c: str(tmp_path))
    for hhmm in cached:
        valid = rn._parse_valid(f"x_20260917_{hhmm}.nids")
        with open(rn.panel_frame_path(icao, "N0B", valid, True), "wb") as f:
            f.write(b"png")

    def fake_download(url, fname, icao_, code, timeout=60):
        events.append(("download", fname[-9:-5]))
        if download is not None:
            return download(fname)
        return str(tmp_path / fname)

    def fake_fetch_alerts(extent, **kw):
        events.append(("fetch_alerts",))
        return [], "12:00 UTC"

    def fake_render(nids, icao_, code, out, wwa=True, wwa_alerts=None, **kw):
        events.append(("render", nids[-9:-5], wwa_alerts))
        with open(out, "wb") as f:
            f.write(b"png")

    monkeypatch.setattr(rn, "download_nids", fake_download)
    monkeypatch.setattr(rn.wwa_overlay, "fetch_alerts", fake_fetch_alerts)
    monkeypatch.setattr(rn, "render_ppi", fake_render)
    monkeypatch.setattr(rn, "_panel_window_km", lambda p: 230.0)
    monkeypatch.setattr(rn, "_say", lambda tag, *parts: events.append(
        (tag, *map(str, parts))))
    return events


def _at(events, pred):
    return [i for i, e in enumerate(events) if pred(e)]


def test_cached_frames_replay_before_any_scan_or_warning_is_fetched(
        monkeypatch, tmp_path):
    """A product browsed an hour ago replays before a single new pixel is
    drawn -- and before the lane waits on the network for anything but the
    listing. The warning fetch used to run first, and resolving the national
    feed's zone geometry held a fully cached loop back by ten seconds and
    more."""
    events = _panel_rig(monkeypatch, tmp_path, "KFFC",
                        scans=["1100", "1105", "1110"],
                        cached=["1100", "1105"])
    assert rn.panel("KFFC", "N0B", 3) == 3
    cached = _at(events, lambda e: e[0] == "PANEL_FRAME"
                 and e[2].endswith(("_1100_w.png", "_1105_w.png")))
    fetched = _at(events, lambda e: e[0] in ("download", "fetch_alerts"))
    assert len(cached) == 2 and fetched
    assert max(cached) < min(fetched), events
    assert [e[1] for e in events if e[0] == "download"] == ["1110"], \
        "a scan whose frame is cached was downloaded anyway"
    assert len(_at(events, lambda e: e[0] == "fetch_alerts")) == 1
    assert [e[1] for e in events if e[0] == "render"] == ["1110"]
    assert events[-1] == ("PANEL_DONE", "3")


def test_a_lane_with_nothing_to_render_never_asks_for_warnings(
        monkeypatch, tmp_path):
    """Every frame cached: nothing to draw polygons on, so no downloads and
    no warning fetch. Every download failed: the same."""
    (tmp_path / "a").mkdir()
    events = _panel_rig(monkeypatch, tmp_path / "a", "KFFC",
                        scans=["1100", "1105"], cached=["1100", "1105"])
    assert rn.panel("KFFC", "N0B", 2) == 2
    assert not _at(events, lambda e: e[0] in ("download", "fetch_alerts")), \
        events

    def broken(fname):
        raise OSError("THREDDS 503")
    (tmp_path / "b").mkdir()
    events = _panel_rig(monkeypatch, tmp_path / "b", "KFFC",
                        scans=["1100", "1105"], cached=[], download=broken)
    assert rn.panel("KFFC", "N0B", 2) == 0
    assert not _at(events, lambda e: e[0] == "fetch_alerts"), events
    assert events[-1] == ("PANEL_DONE", "0")


def test_a_site_the_nws_does_not_cover_renders_without_asking_it(
        monkeypatch, tmp_path):
    """Camp Humphreys is in Korea: no NWS alert can fall in its view, so the
    lane does not pull the national feed to find that out, and it hands the
    renderer an empty list -- None would send render_ppi to fetch them
    itself, once per frame."""
    events = _panel_rig(monkeypatch, tmp_path, "RKSG",
                        scans=["1100", "1105"], cached=[])
    assert rn.panel("RKSG", "N0B", 2) == 2
    assert not _at(events, lambda e: e[0] == "fetch_alerts"), events
    renders = [e for e in events if e[0] == "render"]
    assert [e[1] for e in renders] == ["1105", "1100"]
    assert all(e[2] == [] for e in renders)


def test_the_warning_gate_reaches_every_site_the_nws_covers():
    """nws_alerts_can_reach must never say no to a place the NWS warns for:
    a false no is a warning silently missing from the map. Every WSR-88D's
    panel view but the two in Korea is one of those."""
    import wwa_overlay
    abroad = {"RKJK", "RKSG"}
    for icao, (_name, _st, lat, lon) in nexrad_sites.SITES.items():
        view = rn._degree_extent(lat, lon, 230.0)
        assert wwa_overlay.nws_alerts_can_reach(view) is (icao not in abroad), \
            icao
    # Across the dateline, from either side: the western Aleutians.
    assert wwa_overlay.nws_alerts_can_reach([178.0, 182.0, 50.0, 54.0])
    assert wwa_overlay.nws_alerts_can_reach([-182.0, -178.0, 50.0, 54.0])
    assert not wwa_overlay.nws_alerts_can_reach([-10.0, 5.0, 45.0, 55.0])
    # A view it cannot read costs a fetch, never a warning.
    assert wwa_overlay.nws_alerts_can_reach(None)


def test_storm_total_reads_in_inches(monkeypatch):
    """DTA (product 172) comes out of MetPy as raw hundredths of an inch;
    unscaled, a 5-inch storm total paints as 500 and saturates the ramp."""
    import types
    import numpy as np

    class _Fake:
        def __init__(self, path):
            self.metadata = {}
            self.prod_desc = types.SimpleNamespace(prod_code=172)
            self.sym_block = [[{"data": [[2, 500]], "start_az": [0.0],
                                "end_az": [1.0]}]]
            self.max_range = 230.0

        def map_data(self, raw):
            return np.asarray(raw, dtype=float)

    monkeypatch.setattr(rn, "Level3File", _Fake)
    got = rn.read_level3("unused.nids")
    assert got["kind"] == "radial"
    assert np.allclose(got["data"], [[0.02, 5.0]])


def _dta_product(levels, scale, max_tenths):
    """Product 172 (Digital Storm Total Accumulation) as bytes, laid out as
    the RPG writes it: the 18-byte message header, the 102-byte product
    description block, and one symbology layer holding a digital radial
    packet (code 16), uncompressed. `levels` is one row of 8-bit data levels
    per radial.

    Every description field is copied from a real KVWX DTA off the Unidata
    feed (2026-09-17 00:23Z) except the two the test varies: the scale, a
    float32 across the first two threshold halfwords, and the header's
    maximum accumulation in tenths of an inch. With that file's thresholds
    MetPy builds the same lookup table for this product as for the real one
    (checked by hand when this was written)."""
    import struct
    rows = [bytes(r) for r in levels]
    nbins, delta = len(rows[0]), 3600 // len(rows)
    radials = b"".join(struct.pack(">HhH", nbins, i * delta, delta) + r
                       for i, r in enumerate(rows))
    packet = struct.pack(">HHHhhhH", 16, 0, nbins, 0, 0, 250,
                         len(rows)) + radials
    layer = struct.pack(">hL", -1, len(packet)) + packet
    symbology = struct.pack(">hhLH", -1, 1, 10 + len(layer), 1) + layer
    scale_word = struct.unpack(">2h", struct.pack(">f", scale))
    # scale, offset 0.0, 255 levels, one leading flag (level 0: no rain)
    thresholds = (*scale_word, 0, 0, 0, 255, 1, 0) + (0,) * 8
    description = struct.pack(
        ">hllhhhhhhhlhlhhhh16h7hbbLLL",
        -1, 38260, -87724, 625, 172, 2, 215, 767, 1, 20714, 1392, 20714, 1551,
        20713, 1036, 0, 0, *thresholds,
        max_tenths, 20714, 25, 0, 0, 0, 0,
        3, 0, (18 + 102) // 2, 0, 0)
    body = description + symbology
    header = struct.pack(">HHlLhhH", 172, 20714, 1552, 18 + len(body),
                         851, 0, 3)
    return header + body


@pytest.mark.parametrize("scale,max_tenths,top_in,step_in", [
    (0.5, 44, 4.38, 0.02),     # the feed today: a level is two hundredths
    (1.0, 22, 2.19, 0.01),     # the same levels in a file stepping by one
])
def test_a_storm_total_reads_its_own_header_through_metpys_mapper(
        tmp_path, scale, max_tenths, top_in, step_in):
    """The fake above pins read_level3's arithmetic, never the wire: its
    map_data hands the raw count straight back. Here MetPy's real
    Level3File and mapper decode the product, so a release that starts
    returning 172 in inches (as it already special-cases DVL, EET and DSP),
    or a file with another scale word, cannot make a 4.38-inch total read
    as 0.04 in, or as twice itself, while the fake stays green.

    The header's maximum is the independent check: the RPG writes it
    separately from the data levels, in tenths of an inch."""
    import numpy as np
    path = tmp_path / "Level3_VWX_DTA_20260917_0023.nids"
    path.write_bytes(_dta_product([[0, 1, 125, 219], [0, 0, 2, 219]],
                                  scale, max_tenths))
    header_max = rn.Level3File(str(path)).metadata["max"]
    assert header_max == pytest.approx(max_tenths / 10)
    got = rn.read_level3(str(path))
    assert got["kind"] == "radial"
    assert abs(float(got["data"].max()) - header_max) <= 0.05
    assert float(got["data"].max()) == pytest.approx(top_in)
    assert float(got["data"][0, 1]) == pytest.approx(step_in)     # level 1


def test_digital_velocity_reads_in_knots(monkeypatch):
    """N0G/N1G (154) and N2U/N3U (99) decode in m/s through MetPy's
    DigitalVelMapper; the pane's scale is knots. Unconverted, every speed
    drew at about half its value."""
    import types
    import numpy as np

    class _Mapper:
        units = 'm/s'

        def __call__(self, raw):
            return np.asarray(raw, dtype=float)

    class _Fake:
        def __init__(self, path):
            self.metadata = {}
            self.prod_desc = types.SimpleNamespace(prod_code=154)
            self.sym_block = [[{"data": [[-32.5, 36.0]], "start_az": [0.0],
                                "end_az": [1.0]}]]
            self.max_range = 300.0
            self.map_data = _Mapper()

    monkeypatch.setattr(rn, "Level3File", _Fake)
    got = rn.read_level3("unused.nids")
    assert np.allclose(got["data"], [[-63.17, 69.98]], atol=0.02)


def test_a_legacy_velocity_product_is_left_in_knots(monkeypatch):
    """SRM (N0S, product 56) already comes out of MetPy in knots."""
    import types
    import numpy as np

    class _Fake:
        def __init__(self, path):
            self.metadata = {}
            self.prod_desc = types.SimpleNamespace(prod_code=56)
            self.sym_block = [[{"data": [[-64.0, 64.0]], "start_az": [0.0],
                                "end_az": [1.0]}]]
            self.max_range = 230.0

        def map_data(self, raw):
            return np.asarray(raw, dtype=float)

    monkeypatch.setattr(rn, "Level3File", _Fake)
    assert np.allclose(rn.read_level3("unused.nids")["data"], [[-64.0, 64.0]])


def test_a_real_velocity_scan_agrees_with_its_own_header():
    """Against the wire, when a cached scan is on disk: the product header
    carries the scan's peak inbound/outbound speed in knots, independently of
    MetPy's decode, so the converted field has to reach it."""
    import glob
    import numpy as np
    here = os.path.dirname(os.path.abspath(__file__))
    scans = sorted(glob.glob(os.path.join(here, "cache", "nexrad_l3", "*", "N0G", "*.nids")))
    if not scans:
        pytest.skip("no cached N0G scan on this machine")
    got = rn.read_level3(scans[-1])
    hdr = rn.Level3File(scans[-1]).metadata
    assert abs(float(got["data"].max()) - hdr["max"]) <= 1.5
    assert abs(float(got["data"].min()) - hdr["min"]) <= 1.5


# --- the launcher's side of the lane ------------------------------------------
# frostbyte_gui is imported by these tests alone, so the render-side tests
# above never pay for the launcher or a QApplication. Widgets are kept for Qt
# to reap at exit rather than collected mid-teardown.
_qt_kept = []


def _qt():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import frostbyte_gui                  # WebEngine before the QApplication
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication(["frostbyte-tests"])
    _qt_kept.append(app)
    return frostbyte_gui, app


def _scan_files(folder, stamps):
    """Real little PNGs, one per HHMM stamp, and their PANEL_FRAME valid
    times, oldest first. The pane decodes each with QPixmap."""
    from PyQt6.QtGui import QColor, QPixmap
    os.makedirs(folder, exist_ok=True)
    out = []
    for i, hhmm in enumerate(stamps):
        path = os.path.join(folder, f"kffc_n0b_20260909_{hhmm}_w.png")
        pm = QPixmap(16, 16)
        pm.fill(QColor(40 * i, 80, 120))
        assert pm.save(path)
        out.append((f"2026-09-09T{hhmm[:2]}:{hhmm[2:]}:00+00:00", path))
    return out


class _Lane:
    """The --panel QProcess as the reader sees it: whatever the pipe held
    when readyRead fired, which need not end on a line boundary."""

    def __init__(self):
        self.pending = b""

    def readAllStandardOutput(self):
        out, self.pending = self.pending, b""
        return out


def test_the_pane_reads_the_lanes_lines_however_the_pipe_splits_them(
        tmp_path):
    """_on_nexrad_panel_output is the only reader of the PANEL_* lines that
    panel() speaks. A readyRead hands over whatever the pipe held, so one
    line can arrive in two pieces; stdout and stderr are merged, so a stray
    warning can sit between two frames; Python on Windows ends each line
    with CRLF; and a cache under a profile like C:\\Users\\Jane Doe\\ puts
    a space in every frame's path."""
    gui, app = _qt()
    viewer = gui.NexradSiteViewer()
    _qt_kept.append(viewer)
    viewer.begin("KFFC · Reflectivity (N0B) · last 2 scans", depth=2)
    (old_v, old_p), (new_v, new_p) = _scan_files(
        str(tmp_path / "Jane Doe" / "panel"), ["1405", "1410"])
    lane = _Lane()
    host = types.SimpleNamespace(_nexrad_proc=lane, nexrad_viewer=viewer,
                                 _nexrad_buf="")

    def feed(text):
        lane.pending = text.encode("utf-8")
        gui.WeatherLauncherApp._on_nexrad_panel_output(host)
        app.processEvents()

    def pane_text():
        from PyQt6.QtWidgets import QLabel
        return [lbl.text() for lbl in viewer.findChildren(QLabel)]

    cut = len(new_p) // 2
    feed(f"PANEL_NOTE fetching 2 scans…\nPANEL_FRAME {new_v} {new_p[:cut]}")
    assert viewer.frame_count() == 0, "half a line was read as a frame"
    # Somewhere on the pane; which line of it carries a note is its own call.
    assert "fetching 2 scans…" in pane_text()

    feed(f"{new_p[cut:]}\r\n"
         "UserWarning: a library said something on stderr\n"
         f"PANEL_FRAME {old_v} {old_p}\r\n")
    # Newest first off the wire, oldest first in the loop, paths whole.
    assert viewer.frame_paths() == [old_p, new_p]
    assert not viewer.done()

    feed("PANEL_DONE 2\r\n")
    assert viewer.done()

    # A lane already stopped (a readyRead queued behind the kill) is ignored.
    host._nexrad_proc = None
    lane.pending = f"PANEL_FRAME 2026-09-09T14:15:00+00:00 {new_p}x\n".encode()
    gui.WeatherLauncherApp._on_nexrad_panel_output(host)
    assert viewer.frame_paths() == [old_p, new_p]


@contextlib.contextmanager
def _modals_answered(answer):
    """Hand every modal the code under test opens to answer(widget), once
    each, from inside that modal's own exec() loop, so no test blocks."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QApplication
    seen = []

    def _poll():
        w = QApplication.activeModalWidget()
        if w is not None and not any(w is s for s in seen):
            seen.append(w)
            answer(w)

    timer = QTimer()
    timer.timeout.connect(_poll)
    timer.start(10)
    try:
        yield seen
    finally:
        timer.stop()


def _save_host(gui, tmp_path, monkeypatch, frames):
    """A bare QWidget standing in for the launcher (the save's dialogs and
    relay need a real parent), carrying a pane loaded with `frames`. The
    output root is tmp_path, and Popen is stubbed so no run of this test
    can open a file manager on the desk it runs on."""
    import fb_paths
    from PyQt6.QtWidgets import QWidget
    out_root = tmp_path / "output"
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(out_root))
    monkeypatch.setenv("FROSTBYTE_OUTPUT", str(out_root))
    opened = []
    monkeypatch.setattr(gui.subprocess, "Popen",
                        lambda *a, **k: opened.append(a))
    viewer = gui.NexradSiteViewer()
    viewer.begin("KFFC · Reflectivity (N0B)", depth=len(frames))
    for valid, path in frames:
        viewer.add_frame(valid, path)
    viewer.finish()
    host = QWidget()
    host.nexrad_viewer = viewer
    host._nexrad_fps_value = lambda: 8
    _qt_kept.extend([viewer, host])
    return host, viewer, str(out_root), opened


def _files_under(root):
    return [os.path.join(d, f) for d, _s, names in os.walk(root)
            for f in names]


def test_a_saved_loop_is_the_newest_scans_named_for_the_newest(
        monkeypatch, tmp_path):
    """⤓ Save keeps the NEWEST scans when the reader asks for fewer than are
    loaded (the dialog promises exactly that), keeps them in loop order, and
    names the file for the newest scan in the loop rather than the wall
    clock. ZIP, because its members are the frames themselves and can be
    read back by name. Which folder under the output root it lands in, and
    how the write is run, are left open here."""
    gui, app = _qt()
    import fb_nexrad_tools_gui as ntg
    from PyQt6.QtWidgets import QPushButton
    frames = _scan_files(str(tmp_path / "panel"), ["1400", "1405", "1410"])
    host, viewer, out_root, opened = _save_host(gui, tmp_path, monkeypatch,
                                                frames)

    def answer(w):
        if isinstance(w, ntg.SaveDialog):
            w.frames.setValue(2)
            next(b for b in w.findChildren(QPushButton)
                 if b.text() == "ZIP").click()
        else:
            w.reject()                   # the "Saved" box: Close, not Open

    with _modals_answered(answer) as seen:
        gui.WeatherLauncherApp._nexrad_save(host, "KFFC", "N0B",
                                            "KFFC · Reflectivity (N0B)")
        deadline = time.monotonic() + 20
        while (viewer._status.text().startswith("saving")
               and time.monotonic() < deadline):
            app.processEvents()
            time.sleep(0.01)
    assert seen and isinstance(seen[0], ntg.SaveDialog)
    assert viewer._status.text().startswith("saved"), viewer._status.text()
    written = _files_under(out_root)
    assert [os.path.basename(p) for p in written] == [
        "kffc_n0b_2f_20260909_1410.zip"]
    with zipfile.ZipFile(written[0]) as z:
        assert z.namelist() == [os.path.basename(p) for _v, p in frames[1:]]
    assert not opened


def test_save_with_nothing_loaded_or_a_cancelled_dialog_writes_nothing(
        monkeypatch, tmp_path):
    """An empty pane is not asked how many of its zero scans to keep, and
    Cancel in the dialog is a cancel: no save starts and nothing is
    written."""
    gui, app = _qt()
    import nexrad_tools
    import fb_nexrad_tools_gui as ntg
    from PyQt6.QtWidgets import QPushButton
    saves = []
    monkeypatch.setattr(nexrad_tools, "save_loop",
                        lambda *a, **k: saves.append(a))

    host, viewer, out_root, _opened = _save_host(gui, tmp_path, monkeypatch,
                                                 [])
    with _modals_answered(lambda w: w.reject()) as seen:
        gui.WeatherLauncherApp._nexrad_save(host, "KFFC", "N0B", "KFFC")
        app.processEvents()
    assert seen == [], "an empty pane opened the save dialog"
    assert "nothing" in viewer._status.text()

    frames = _scan_files(str(tmp_path / "panel"), ["1400", "1405"])
    host, viewer, out_root, _opened = _save_host(gui, tmp_path, monkeypatch,
                                                 frames)

    def cancel(w):
        next(b for b in w.findChildren(QPushButton)
             if b.text() == "Cancel").click()

    with _modals_answered(cancel) as seen:
        gui.WeatherLauncherApp._nexrad_save(host, "KFFC", "N0B", "KFFC")
        for _ in range(20):
            app.processEvents()
            time.sleep(0.01)
    assert len(seen) == 1 and isinstance(seen[0], ntg.SaveDialog)
    assert saves == []
    assert _files_under(out_root) == []
