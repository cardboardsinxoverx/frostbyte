"""The NEXRAD dual-pol browser's render side: the COD product menu, the
colortables, the VAD parser and the fetch windowing — everything that can be
pinned without a wire."""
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
        ("Other Products", (("DVL", "VIL"), ("EET", "Echo Tops"), ("NVW", "VWP"), ("HHC", "HHC"),
                            ("NOWC", "Nowcast"))),
    )
    assert rn.IMAGE_COUNTS == (6, 12, 24, 48, 96, 200)


def test_every_menu_code_has_a_product_entry_and_style():
    menu_codes = [c for _sec, entries in rn.PRODUCT_MENU for c, _ in entries]
    # The TDWRs' own codes are not on COD's menu: the tilt buttons reach
    # them at a T site (nexrad_sites.site_product).
    assert sorted(menu_codes) == sorted(c for c in rn.PRODUCTS
                                        if c not in rn.TDWR_CODES)
    assert {rn.site_product("TATL", c) for c in menu_codes} - {None} \
        == set(rn.TDWR_CODES) | {"NVW"}
    for code in menu_codes + list(rn.TDWR_CODES):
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
    """Inbound cool (greens, then lavender and blue), outbound warm (reds
    into yellow), the turn exactly at 0 kt -- a velocity plate whose colors
    cross anywhere else misreads every couplet."""
    zero_bin = rn._VEL_BOUNDS.index(0.)
    for c in rn._VEL_COLORS[:zero_bin]:            # every inbound bin
        r, g, b = (int(c[k:k + 2], 16) for k in (1, 3, 5))
        assert max(g, b) >= r, c
    for c in rn._VEL_COLORS[zero_bin:]:            # every outbound bin
        r, g, b = (int(c[k:k + 2], 16) for k in (1, 3, 5))
        assert r >= g and r >= b, c


def test_velocity_is_the_radaromega_bv_table():
    """Evan picked wxtools.org's RadarOmega BV bar whole: the outbound side
    brightens dark red -> red -> yellow. Its stops land on the bins."""
    def at(v):
        return rn._VEL_COLORS[rn._VEL_BOUNDS.index(v)]
    assert rn._VEL_BOUNDS[0] == -120. and rn._VEL_BOUNDS[-1] == 120.
    r, g, b = (int(at(58.)[k:k + 2], 16) for k in (1, 3, 5))
    assert r > 240 and g > 220 and b < 30        # ~60 kt is yellow
    r, g, b = (int(at(28.)[k:k + 2], 16) for k in (1, 3, 5))
    assert r > 200 and g < 50                    # ~30 kt is red
    assert rn.RANGE_FOLD_COLOR == '#64009e'
    assert rn.product_style("N0G")["ticks"][0] == -120.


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


class _Resp:
    def __init__(self, status, text=""):
        self.status_code = status
        self.text = text


def test_a_dead_feed_is_not_an_empty_day(monkeypatch):
    """A 404 is a day with no directory, which is an empty list. A 503, or
    no answer at all, is the feed being down -- and it used to come back as
    the same empty list, so a dead THREDDS read as an idle product."""
    import requests
    answers = {}
    monkeypatch.setattr(rn.requests, "get",
                        lambda url, timeout=30: answers["next"](url))

    answers["next"] = lambda url: _Resp(404)
    assert rn._day_files("N0B", "KVWX", "20260917") == []
    answers["next"] = lambda url: _Resp(200, 'name="Level3_VWX_N0B_20260917'
                                              '_0017.nids"')
    assert [f for f, _u in rn._day_files("N0B", "KVWX", "20260917")] == \
        ["Level3_VWX_N0B_20260917_0017.nids"]

    def boom(exc):
        def _raise(url):
            raise exc
        return _raise
    for answer, why in ((lambda url: _Resp(503), "HTTP 503"),
                        (boom(requests.Timeout("slow")), "no answer"),
                        (boom(requests.ConnectionError("refused")),
                         "could not connect")):
        answers["next"] = answer
        try:
            rn._day_files("N0B", "KVWX", "20260917")
        except RuntimeError as e:
            assert "not answering" in str(e) and why in str(e), str(e)
        else:
            pytest.fail(f"{why} was listed as an empty day")


def test_the_walk_back_stops_at_the_first_failed_listing(monkeypatch):
    """Every step back is another 30 s timeout on a hung server; a feed down
    today is down for yesterday too. Nothing listed yet: say so. Some days
    listed: the loop is what they hold."""
    calls = []
    today = _dt.datetime.now(_dt.timezone.utc).strftime('%Y%m%d')

    def fake_get(url, timeout=30):
        calls.append(url)
        if today in url and plan["today_ok"]:
            return _Resp(200, 'name="Level3_VWX_N0B_20260917_0017.nids"')
        return _Resp(503)
    monkeypatch.setattr(rn.requests, "get", fake_get)

    plan = {"today_ok": False}
    with pytest.raises(RuntimeError, match="HTTP 503"):
        rn.recent_nexrad_files("KVWX", "N0B", 24)
    assert len(calls) == 1, calls

    calls.clear()
    plan["today_ok"] = True
    got = rn.recent_nexrad_files("KVWX", "N0B", 24)
    assert [f for f, _u in got] == ["Level3_VWX_N0B_20260917_0017.nids"]
    assert len(calls) == 2, calls


def test_the_panel_says_the_feed_is_down_rather_than_idle(monkeypatch):
    said = []
    monkeypatch.setattr(rn, "_say", lambda tag, *parts: said.append(
        (tag, " ".join(map(str, parts)))))

    monkeypatch.setattr(rn.requests, "get", lambda url, timeout=30: _Resp(503))
    for code in ("N0B", "NVW"):
        said.clear()
        assert rn.panel("KVWX", code, 24) == 0
        errors = [t for tag, t in said if tag == "PANEL_ERROR"]
        assert errors and "not answering (HTTP 503)" in errors[0], said
        assert not any("idle" in t for _tag, t in said), said
        assert said[-1] == ("PANEL_DONE", "0")

    # A feed that answers with nothing: only OHA and DTA can be idle; any
    # other product with no files means the radar, and the ! button says why.
    monkeypatch.setattr(rn.requests, "get", lambda url, timeout=30: _Resp(404))
    for code, want in (("N0B", "radar may be down"), ("OHA", "may be idle")):
        said.clear()
        assert rn.panel("KVWX", code, 24) == 0
        errors = [t for tag, t in said if tag == "PANEL_ERROR"]
        assert errors and want in errors[0], said
        assert "between storms" not in errors[0]


def test_scans_listed_but_not_served_are_said(monkeypatch, tmp_path):
    import requests

    def broken(fname):
        err = requests.HTTPError("503 Server Error")
        err.response = _Resp(503)
        raise err
    events = _panel_rig(monkeypatch, tmp_path, "KFFC",
                        scans=["1100", "1105"], cached=[], download=broken)
    assert rn.panel("KFFC", "N0B", 2) == 0
    errors = [e for e in events if e[0] == "PANEL_ERROR"]
    assert errors and "would not serve them (HTTP 503)" in " ".join(errors[0])


def test_filename_valid_time():
    v = rn._parse_valid("Level3_LOT_N0B_20260907_1105.nids")
    assert v == _dt.datetime(2026, 9, 7, 11, 5, tzinfo=_dt.timezone.utc)
    assert rn._parse_valid("garbage.nids") is None


# --- the site catalog -------------------------------------------------------
def test_site_catalog_shape():
    assert len(nexrad_sites.SITES) >= 200
    for icao in ("KLOT", "KFFC", "PGUA", "TJUA", "YSSY", "YMML", "YBBN", "YPPH", "LFPG", "MMMX", "VIDP", "OMDB", "OERK", "OTHH"):
        assert icao in nexrad_sites.SITES
    for icao, (name, _st, lat, lon) in nexrad_sites.SITES.items():
        assert len(icao) == 4 and icao.isupper()
        assert name
        assert -50 <= lat <= 72 and -180 <= lon <= 180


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


def test_panel_cache_slots_key_on_the_warning_overlay():
    """A scan with the WWA polygons baked on is a different picture from
    the same scan without them — flipping the switch must not replay the
    wrong cache slot."""
    v = _dt.datetime(2026, 9, 7, 11, 5, tzinfo=_dt.timezone.utc)
    w = rn.panel_frame_path('KLOT', 'N0B', v, True)
    nw = rn.panel_frame_path('KLOT', 'N0B', v, False)
    assert w != nw
    assert os.path.basename(w) == "klot_n0b_20260907_1105_wt_vcp_L.png"
    assert os.path.basename(nw) == "klot_n0b_20260907_1105_nw_vcp_L.png"
    # velocity drawn before the knots fix must never be replayed, and no
    # product that folds replays a frame drawn before folds were painted
    assert rn.panel_frame_path('KLOT', 'N0G', v, False).endswith("_nw_kt_bv_rf2_vcp_L.png")
    assert rn.panel_frame_path('KLOT', 'N0C', v, True).endswith("_wt_rf2_vcp_L.png")
    assert rn.panel_frame_path('KLOT', 'HHC', v, True).endswith("_wt_rf2_vcp_L.png")
    # a frame whose labels ride beside it never shares a slot with one
    # that has them baked in
    assert rn.panel_frame_path('KLOT', 'N0B', v, True, overlay=True) == \
        w[:-4] + "_ov.png"
    # ...and the slots live in the CACHE, never the output tree.
    assert "cache" in w.lower()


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


def test_the_limit_ring_is_the_products_reach_not_the_window(monkeypatch,
                                                            tmp_path):
    """The panel dictates a 300 km window for Base Reflectivity, whose
    reach is 460 km. The limit ring used to take the WINDOW as its radius
    there, so every panel frame carried a circle inscribed in the frame --
    touching all four edges, meaning nothing -- that the same scan rendered
    from the CLI (window chosen, not dictated) did not."""
    import numpy as np

    def scan(reach):
        return {"kind": "radial", "az": np.arange(0.0, 361.0, 90.0),
                "rng": np.linspace(0.0, reach, 3),
                "data": np.ma.masked_all((4, 2)), "valid": None, "el": 0.5,
                "lat": None, "lon": None}

    rings = []
    monkeypatch.setattr(rn, "_draw_range_rings",
                        lambda ax, max_km: rings.append(max_km))
    for reach, window in ((460.0, None), (460.0, 300.0), (230.0, 300.0)):
        monkeypatch.setattr(rn, "read_level3", lambda p, r=reach: scan(r))
        rn.render_ppi("unused.nids", "KVWX", "N0B", str(tmp_path / "f.png"),
                      wwa=False, counties=False, dpi=30, view_km=window)
    assert rings == [460.0, 460.0, 230.0]
    # a file with nothing to draw falls back to the Level III 230 km reach
    rings.clear()
    monkeypatch.setattr(rn, "read_level3", lambda p: {"kind": "empty"})
    rn.render_ppi("unused.nids", "KVWX", "N0B", str(tmp_path / "e.png"),
                  wwa=False, counties=False, dpi=30, view_km=300.0)
    assert rings == [230.0]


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

    def fake_fetch_alerts(extent, since=None, **kw):
        events.append(("fetch_alerts",))
        return []

    def fake_render(nids, icao_, code, out, wwa=True, wwa_alerts=None, **kw):
        events.append(("render", nids[-9:-5], wwa_alerts))
        with open(out, "wb") as f:
            f.write(b"png")

    monkeypatch.setattr(rn, "download_nids", fake_download)
    monkeypatch.setattr(rn.wwa_overlay, "fetch_alert_timeline",
                        fake_fetch_alerts)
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
                 and e[2].endswith(("_1100_wt_vcp_L.png", "_1105_wt_vcp_L.png")))
    fetched = _at(events, lambda e: e[0] in ("download", "fetch_alerts"))
    assert len(cached) == 2 and fetched
    assert max(cached) < min(fetched), events
    assert [e[1] for e in events if e[0] == "download"] == ["1110"], \
        "a scan whose frame is cached was downloaded anyway"
    assert len(_at(events, lambda e: e[0] == "fetch_alerts")) == 1
    assert [e[1] for e in events if e[0] == "render"] == ["1110"]
    assert events[-1] == ("PANEL_DONE", "3")


def _files_aged(d, names, start_age_s):
    """Create `names` in `d`, oldest first, one second apart, ending
    `start_age_s` seconds ago."""
    import time
    now = time.time()
    out = []
    for k, name in enumerate(names):
        p = d / name
        p.write_bytes(b"x")
        t = now - start_age_s - (len(names) - k)
        os.utime(p, (t, t))
        out.append(str(p))
    return out


def test_the_panel_frame_cache_is_pruned(tmp_path):
    """The panel dirs hold only PNGs and the prune only ever looked at
    .nids, so nothing was deleted: a site left on screen grew by about a
    megabyte a scan, forever, for every product browsed."""
    pngs = _files_aged(tmp_path, [f"kvwx_n0b_20260917_{k:04d}_w.png"
                                  for k in range(300)], 60)
    rn._prune_cache(str(tmp_path), suffix='.png', protect=pngs[:3])
    left = sorted(os.listdir(tmp_path))
    # the newest 260 stay, and so do the three the lane just served
    assert left == sorted(os.path.basename(p) for p in pngs[:3] + pngs[40:])


def test_the_prune_sweeps_temp_files_a_killed_write_left(tmp_path):
    stale = _files_aged(tmp_path, ["a.nids.part", "b.png.tmp.png"], 3600)
    fresh = _files_aged(tmp_path, ["c.nids.part", "d.png.tmp.png"], 5)
    kept = _files_aged(tmp_path, ["e.png", "f.nids"], 3600)
    rn._prune_cache(str(tmp_path))
    left = set(os.listdir(tmp_path))
    assert not left & {os.path.basename(p) for p in stale}
    assert {os.path.basename(p) for p in fresh + kept} <= left
    # the NIDS default never touches a panel frame
    rn._prune_cache(str(tmp_path), keep=1)
    assert "e.png" in os.listdir(tmp_path)


def test_a_panel_lane_prunes_its_frame_dir_but_not_the_loop_it_served(
        monkeypatch, tmp_path):
    old = _files_aged(tmp_path, [f"kffc_n0b_20260916_{k:04d}_w.png"
                                 for k in range(300)], 7200)
    events = _panel_rig(monkeypatch, tmp_path, "KFFC",
                        scans=["1100", "1105", "1110"],
                        cached=["1100", "1105"])
    # the two replayed frames are older than every frame in the dir
    for hhmm in ("1100", "1105"):
        valid = rn._parse_valid(f"x_20260917_{hhmm}.nids")
        path = rn.panel_frame_path("KFFC", "N0B", valid, True)
        os.utime(path, (1, 1))
    assert rn.panel("KFFC", "N0B", 3) == 3
    left = set(os.listdir(tmp_path))
    assert len(left) <= 263, len(left)
    assert os.path.basename(old[0]) not in left
    spoken = [e[2] for e in events if e[0] == "PANEL_FRAME"]
    assert len(spoken) == 3 and all(os.path.exists(p) for p in spoken)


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


class _Clock:
    """A stand-in AlertTimeline: at(when) answers with the moment asked."""

    def __init__(self):
        self.asked = []

    def at(self, when):
        self.asked.append(when)
        return [when]


def test_each_frame_wears_the_warnings_of_its_own_scan(monkeypatch, tmp_path):
    """Evan, 2026-09-29: "the warnings should trail with the loop". The
    lane asks the timeline from the oldest frame it will draw, and every
    render gets the alerts in effect at its own scan -- not one list, this
    minute's, on all of them."""
    events = _panel_rig(monkeypatch, tmp_path, "KAMA",
                        scans=["1100", "1105", "1110"], cached=["1100"])
    clock = _Clock()
    since = []
    monkeypatch.setattr(rn.wwa_overlay, "fetch_alert_timeline",
                        lambda extent, s=None, **kw: since.append(s) or clock)
    assert rn.panel("KAMA", "N0B", 3) == 3
    assert since == [rn._parse_valid("x_20260917_1105.nids")]
    renders = {e[1]: e[2] for e in events if e[0] == "render"}
    assert set(renders) == {"1105", "1110"}
    for hhmm, alerts in renders.items():
        assert alerts == [rn._parse_valid(f"x_20260917_{hhmm}.nids")]


def test_the_newest_fresh_scan_wears_the_warnings_out_now():
    """A warning issued since the newest scan is on that frame now, as on
    COD (drawn as its scan lands) -- not a volume later. Only the newest,
    and only while its scan is fresh; a plain list is every frame's."""
    now = _dt.datetime.now(_dt.timezone.utc)
    fresh, older = now - _dt.timedelta(minutes=4), now - _dt.timedelta(minutes=9)
    clock = _Clock()
    assert rn._frame_alerts(clock, fresh, live_from=fresh)[0] >= now
    assert rn._frame_alerts(clock, older, live_from=fresh) == [older]
    stale = now - _dt.timedelta(seconds=rn.LIVE_EDGE_S + 60)
    assert rn._frame_alerts(clock, stale, live_from=stale) == [stale]
    assert rn._frame_alerts(clock, fresh) == [fresh]
    assert rn._frame_alerts(["x"], fresh, live_from=fresh) == ["x"]


def test_the_warning_gate_reaches_every_site_the_nws_covers():
    """nws_alerts_can_reach must never say no to a place the NWS warns for:
    a false no is a warning silently missing from the map. Every WSR-88D's
    panel view in US jurisdiction (K*, P*, TJ*) is one of those."""
    import wwa_overlay
    us_sites = {icao for icao in nexrad_sites.SITES if icao.startswith(("K", "P", "TJ"))}
    for icao in us_sites:
        name, st, lat, lon = nexrad_sites.SITES[icao]
        view = rn._degree_extent(lat, lon, 230.0)
        assert wwa_overlay.nws_alerts_can_reach(view) is True, icao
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
    here = _fb_sources.ROOT
    scans = sorted(glob.glob(os.path.join(here, "cache", "nexrad_l3", "*", "N0G", "*.nids")))
    if not scans:
        pytest.skip("no cached N0G scan on this machine")
    got = rn.read_level3(scans[-1])
    hdr = rn.Level3File(scans[-1]).metadata
    assert abs(float(got["data"].max()) - hdr["max"]) <= 1.5
    assert abs(float(got["data"].min()) - hdr["min"]) <= 1.5


# --- range folding: painted, never left blank --------------------------------
# Threshold blocks copied from real KVWX scans (2026-09-17 00:17Z), so the
# decode below runs MetPy's own mappers exactly as a file would drive them.
_THRESHOLDS = {
    154: [-635, 5, 254, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],       # N0G
    56: [-32766, 320, 306, 292, 282, 276, 266, 257, 0, 522, 532, 538,
         548, 562, 576, -32765],                                     # N0S
    177: [16256, 0, 0, 0, 0, 255, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],     # HHC
    161: [17302, 0, -15758, 0, 0, 255, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0],  # N0C
    172: [16128, 0, 0, 0, 0, 255, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0],     # DTA
    153: [-320, 5, 254, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],      # N0B
}


def _decode_raw(monkeypatch, prod_code, mapper_cls, raw):
    import types
    thresholds = _THRESHOLDS[prod_code]
    mapper = mapper_cls(types.SimpleNamespace(thresholds=thresholds))

    class _Fake:
        def __init__(self, path):
            self.metadata = {}
            self.prod_desc = types.SimpleNamespace(prod_code=prod_code)
            self.sym_block = [[{"data": raw, "start_az": [0.0, 1.0],
                                "end_az": [1.0, 2.0]}]]
            self.max_range = 230.0
            self.thresholds = thresholds
            self.map_data = mapper

    monkeypatch.setattr(rn, "Level3File", _Fake)
    return rn.read_level3("unused.nids")


def test_range_folded_gates_are_told_apart_from_no_return(monkeypatch):
    """MetPy decodes a folded gate and an empty one to the same NaN, so the
    folded sectors of a velocity scan drew transparent -- clear air, to the
    eye -- while the product note promised purple and the HHC key carried a
    "Range folded" swatch nothing could ever paint. The raw level still
    says which is which, for every product that folds."""
    import numpy as np
    from metpy.io import nexrad as mn

    cases = [
        (154, mn.DigitalVelMapper, [[0, 1, 2, 130], [1, 1, 200, 0]]),
        (56, mn.LegacyMapper, [[0, 15, 8, 3], [15, 15, 9, 0]]),
        (177, mn.DigitalHMCMapper, [[0, 150, 60, 70], [150, 150, 80, 0]]),
        (161, mn.GenericDigitalMapper, [[0, 1, 200, 180], [1, 1, 190, 0]]),
    ]
    for code, cls, raw in cases:
        got = _decode_raw(monkeypatch, code, cls, raw)
        assert got["rf"] is not None, code
        assert got["rf"].tolist() == [[False, True, False, False],
                                      [True, True, False, False]], code
        # the decoded field itself is unchanged: folded gates stay masked
        assert bool(np.all(got["data"].mask[got["rf"]])), code

    # Products with no fold level carry none, even on the same raw values.
    for code, cls in ((172, mn.GenericDigitalMapper),
                      (153, mn.DigitalRefMapper)):
        got = _decode_raw(monkeypatch, code, cls, [[0, 1, 2, 3], [1, 1, 4, 0]])
        assert got["rf"] is None, code
    # ...and a scan that folds nowhere carries no mask to paint.
    got = _decode_raw(monkeypatch, 154, mn.DigitalVelMapper,
                      [[0, 2, 3, 4], [5, 6, 7, 0]])
    assert got["rf"] is None


def test_range_folded_gates_paint_purple(monkeypatch, tmp_path):
    """The render paints the folded gates in the one range-fold color --
    the purple the velocity note names and the HHC key shows."""
    import numpy as np
    from PIL import Image

    def fake_scan(rf):
        az = np.arange(0.0, 361.0, 1.0)
        rng = np.linspace(0.0, 230.0, 47)
        data = np.ma.masked_all((360, 46))
        return {"kind": "radial", "az": az, "rng": rng, "data": data,
                "rf": rf, "valid": None, "el": 0.5, "lat": None, "lon": None}

    folded = np.zeros((360, 46), dtype=bool)
    folded[20:70, 10:40] = True                # a wedge NE of the site

    def purple(path):
        px = np.asarray(Image.open(path).convert("RGB")).astype(int)
        # the HHC key's swatch: the color a folded gate is promised
        hexc = rn.HHC_CLASSES[15][1]
        want = np.array([int(hexc[i:i + 2], 16) for i in (1, 3, 5)])
        return int((np.abs(px - want).sum(axis=-1) < 12).sum())

    counts = {}
    for name, rf in (("folded", folded), ("clear", None)):
        monkeypatch.setattr(rn, "read_level3", lambda p, rf=rf: fake_scan(rf))
        out = tmp_path / f"{name}.png"
        rn.render_ppi("unused.nids", "KVWX", "N0G", str(out), wwa=False,
                      counties=False, dpi=40)
        counts[name] = purple(out)
    assert counts["clear"] == 0
    assert counts["folded"] > 500, counts
    assert rn.HHC_CLASSES[15][0] == "Range folded"


def _dta_product(levels, scale, max_tenths):
    """Product 172 (Digital Storm Total Accumulation) as bytes, laid out as
    the RPG writes it: the 18-byte message header, the 102-byte product
    description block, and one symbology layer holding a digital radial
    packet (code 16), uncompressed. `levels` is one row of 8-bit data levels
    per radial."""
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
    (0.5, 44, 4.38, 0.02),
    (1.0, 22, 2.19, 0.01),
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
    can open a file manager on the desk it runs on. ffmpeg is let through:
    the MP4 save IS a Popen, and stubbing it out would test the stub."""
    import fb_paths
    from PyQt6.QtWidgets import QWidget
    out_root = tmp_path / "output"
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(out_root))
    monkeypatch.setenv("FROSTBYTE_OUTPUT", str(out_root))
    opened = []
    real_popen = gui.subprocess.Popen

    def popen(*a, **k):
        cmd = (a[0] if a else k.get("args")) or []
        if cmd and os.path.basename(str(cmd[0])).startswith("ffmpeg"):
            return real_popen(*a, **k)
        opened.append(a)
    monkeypatch.setattr(gui.subprocess, "Popen", popen)
    viewer = gui.NexradSiteViewer()
    viewer.begin("KFFC · Reflectivity (N0B)", depth=len(frames), code="N0B")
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
    clock. ZIP, because its members are the saved frames -- the view as the
    pane shows it, one per scan -- and can be read back by name. Which
    folder under the output root it lands in, and how the write is run, are
    left open here."""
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
        assert z.namelist() == ["kffc_n0b_20260909_1405.png",
                                "kffc_n0b_20260909_1410.png"]
    assert not opened


def test_the_save_dialog_offers_mp4_and_files_one(monkeypatch, tmp_path):
    """MP4 sits beside GIF and ZIP, and picking it lands a playable video in
    the same radar_nexrad folder under the same name, extension apart."""
    if not __import__("nexrad_tools").ffmpeg_exe():
        pytest.skip("no ffmpeg on this machine")
    gui, app = _qt()
    import fb_nexrad_tools_gui as ntg
    from PyQt6.QtWidgets import QPushButton
    frames = _scan_files(str(tmp_path / "panel"), ["1400", "1405", "1410"])
    host, viewer, out_root, opened = _save_host(gui, tmp_path, monkeypatch,
                                                frames)

    def answer(w):
        if isinstance(w, ntg.SaveDialog):
            next(b for b in w.findChildren(QPushButton)
                 if b.text() == "MP4").click()
        else:
            w.reject()

    with _modals_answered(answer) as seen:
        gui.WeatherLauncherApp._nexrad_save(host, "KFFC", "N0B", "KFFC")
        deadline = time.monotonic() + 30
        while (viewer._status.text().startswith("saving")
               and time.monotonic() < deadline):
            app.processEvents()
            time.sleep(0.01)
    assert seen and isinstance(seen[0], ntg.SaveDialog)
    assert viewer._status.text().startswith("saved"), viewer._status.text()
    written = _files_under(out_root)
    assert [os.path.basename(p) for p in written] == [
        "kffc_n0b_3f_20260909_1410.mp4"]
    assert os.path.getsize(written[0]) > 0
    assert not opened


def test_mp4_is_grayed_when_there_is_no_ffmpeg(monkeypatch):
    """No encoder on the machine: the button says so on its face rather than
    taking the pick and failing after the reader chose a frame count."""
    gui, _app = _qt()                                        # noqa: F841
    import nexrad_tools
    import fb_nexrad_tools_gui as ntg
    from PyQt6.QtWidgets import QPushButton
    monkeypatch.setattr(nexrad_tools, "ffmpeg_exe", lambda: "")
    dlg = ntg.SaveDialog(None, 12)
    _qt_kept.append(dlg)
    mp4 = [b for b in dlg.findChildren(QPushButton) if "MP4" in b.text()]
    assert len(mp4) == 1 and not mp4[0].isEnabled()
    assert "ffmpeg" in mp4[0].text() and "ffmpeg" in mp4[0].toolTip()
    for other in ("GIF", "ZIP"):
        assert next(b for b in dlg.findChildren(QPushButton)
                    if b.text() == other).isEnabled()
    monkeypatch.setattr(nexrad_tools, "ffmpeg_exe", lambda: "/usr/bin/ffmpeg")
    dlg2 = ntg.SaveDialog(None, 12)
    _qt_kept.append(dlg2)
    assert next(b for b in dlg2.findChildren(QPushButton)
                if b.text() == "MP4").isEnabled()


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


def test_pane_drawn_frames_are_the_panes_shape_and_keyed_apart():
    """--aspect/--pane-h: a frame drawn for a pane is its shape, at twice
    its pixels, and never shares a cache slot with a frame for another."""
    v = _dt.datetime(2026, 9, 21, 12, 0, tzinfo=_dt.timezone.utc)
    p = rn.panel_frame_path('KHTX', 'N0B', v, True, view_km=300, aspect=2.5,
                            pane_h=300)
    assert p.endswith("_wt_r300_a2p5_p300_vcp_L.png")
    assert rn.panel_frame_path('KHTX', 'N0B', v, True, view_km=300) != p


# --- the Smooth switch (render_ppi's smooth, smooth_gates) -------------------
def _smooth_at(az_edges, rng_edges, data, az_deg, r_km, rf=None):
    """smooth_gates at one point: a 1x1 grid whose pixel center is there."""
    import numpy as np
    x = r_km * 1000.0 * np.sin(np.radians(az_deg))
    y = r_km * 1000.0 * np.cos(np.radians(az_deg))
    img, rfi = rn.smooth_gates(az_edges, rng_edges, data, (x - 1, x + 1),
                               (y - 1, y + 1), 1, 1, rf=rf)
    v = None if img.mask[0, 0] else float(img[0, 0])
    return v, (None if rfi is None else not bool(rfi.mask[0, 0]))


def _block_scan():
    """1 deg x 1 km gates; echo only in radials 10-19 (10-20 deg) and gates
    40-49 (40-50 km), valued by gate index."""
    import numpy as np
    az = np.arange(0.0, 361.0, 1.0)
    rng = np.arange(0.0, 101.0, 1.0)
    vals = np.tile(np.arange(100, dtype=float), (360, 1))
    mask = np.ones(vals.shape, dtype=bool)
    mask[10:20, 40:50] = False
    return az, rng, np.ma.masked_array(vals, mask=mask)


def test_smoothing_blends_values_between_gate_centers():
    az, rng, data = _block_scan()
    # on a gate's center: the gate's own value
    assert _smooth_at(az, rng, data, 15.5, 44.5)[0] == pytest.approx(44.0)
    # halfway between two gate centers: their mean -- values blend, not
    # colors, so the pixel is still a value on the product's scale
    assert _smooth_at(az, rng, data, 15.5, 45.0)[0] == pytest.approx(44.5)
    assert _smooth_at(az, rng, data, 15.5, 45.25)[0] == pytest.approx(44.75)


def test_smoothing_keeps_the_echo_edge_where_the_blocks_had_it():
    """A pixel is echo where at least half its footprint is: the edge stays
    halfway between the last gate and its empty neighbor (the flat draw's
    edge), rounded, and nothing leaks past it."""
    az, rng, data = _block_scan()
    assert _smooth_at(az, rng, data, 15.5, 49.8)[0] == pytest.approx(49.0)
    assert _smooth_at(az, rng, data, 15.5, 50.3)[0] is None
    assert _smooth_at(az, rng, data, 19.8, 45.5)[0] is not None
    assert _smooth_at(az, rng, data, 20.3, 45.5)[0] is None
    assert _smooth_at(az, rng, data, 60.0, 45.5)[0] is None


def test_smoothing_wraps_north_and_starts_anywhere():
    """Level III radials start wherever the antenna was; the circle closes
    across 360/0 as anywhere else."""
    import numpy as np
    start = 184.0
    az = (start + np.arange(0.0, 361.0, 1.0)) % 360.0
    rng = np.arange(0.0, 11.0, 1.0)
    cen = (az[:-1] + 0.5) % 360.0
    vals = np.where(np.isclose(cen, 359.5), 10.0,
                    np.where(np.isclose(cen, 0.5), 20.0, 0.0))
    data = np.ma.masked_array(np.tile(vals[:, None], (1, 10)))
    assert _smooth_at(az, rng, data, 0.0, 5.5)[0] == pytest.approx(15.0)
    assert _smooth_at(az, rng, data, 359.5, 5.5)[0] == pytest.approx(10.0)


def test_smoothing_does_not_bridge_missing_radials():
    """A 10 deg hole in the scan is a hole, not a blend of its two sides."""
    import numpy as np
    az = np.concatenate((np.arange(0.0, 101.0, 1.0),
                         np.arange(110.0, 361.0, 1.0)))
    rng = np.arange(0.0, 11.0, 1.0)
    n = len(az) - 1
    data = np.ma.masked_array(np.full((n, 10), 30.0))
    data[100, :] = np.ma.masked                     # the hole's own radial
    assert _smooth_at(az, rng, data, 105.0, 5.5)[0] is None
    assert _smooth_at(az, rng, data, 99.7, 5.5)[0] == pytest.approx(30.0)


def test_smoothing_carries_the_range_folded_gates():
    import numpy as np
    az, rng, data = _block_scan()
    rf = np.zeros(data.shape, dtype=bool)
    rf[30:40, 40:50] = True
    assert _smooth_at(az, rng, data, 35.5, 45.5, rf=rf)[1] is True
    # an echo pixel is never also painted folded
    assert not _smooth_at(az, rng, data, 15.5, 45.5, rf=rf)[1]


def test_smoothed_frames_keep_a_cache_slot_of_their_own():
    v = _dt.datetime(2026, 9, 28, 12, 0, tzinfo=_dt.timezone.utc)
    flat = rn.panel_frame_path('KBIS', 'N0B', v, True, overlay=True,
                               vector_map=True)
    sm = rn.panel_frame_path('KBIS', 'N0B', v, True, overlay=True,
                             vector_map=True, smooth=True)
    assert sm == flat[:-4] + "_sm.png"
    l2 = rn.panel_frame_path('KBIS', 'L2VEL@0.5', v, True, smooth=True,
                             stamp="20260928_120000")
    assert l2.endswith("_sm.png")
    # classes are drawn one way only, so they keep one slot
    for code in ('HHC', 'NVW'):
        assert rn.panel_frame_path('KBIS', code, v, True, smooth=True) == \
            rn.panel_frame_path('KBIS', code, v, True)


def test_a_smoothed_frame_carries_layers_that_register(tmp_path, monkeypatch):
    """The threshold layers are saved off the same resampled field, so the
    viewer's floor and hover read what the smoothed picture shows."""
    import numpy as np
    from PIL import Image
    import nexrad_tools as nt
    data = np.ma.array(np.tile(np.linspace(-20, 60, 40), (36, 1)))
    monkeypatch.setattr(rn, "read_level3", lambda _p: dict(
        kind="radial", az=np.linspace(0, 360, 37), rng=np.linspace(0, 200, 41),
        data=data, rf=None, valid=None, el=0.5, lat=None, lon=None,
        vcp=212, op_mode=2))
    monkeypatch.setenv("FB_NO_TOPO", "1")
    frames = {}
    for sm in (False, True):
        frame = str(tmp_path / f"f{int(sm)}.png")
        rn.render_ppi("x.nids", "KHTX", "N0B", frame, wwa=False,
                      counties=False, view_km=300, aspect=2.0, pane_h=300,
                      layers_to=frame, smooth=sm)
        frames[sm] = frame
    clear_p, idx_p = nt.layer_paths(frames[True])
    F = np.asarray(Image.open(frames[True]).convert("RGB"))
    C = np.asarray(Image.open(clear_p).convert("RGB"))
    I = np.asarray(Image.open(idx_p).convert("L"))
    assert F.shape == C.shape and I.shape == F.shape[:2]
    assert (I > 0).any()
    same = np.all(F == C, axis=2)
    assert (I[same] == 0).mean() > 0.97, "an index where the echo is not"
    assert (I[~same] > 0).mean() > 0.97, "echo with no index under it"
    flat = np.asarray(Image.open(frames[False]).convert("RGB"))
    assert flat.shape == F.shape and (flat != F).any(), "smooth drew nothing new"


def test_the_cli_asks_for_smoothing(monkeypatch):
    seen = {}
    monkeypatch.setattr(rn, "panel", lambda *a, **kw: seen.update(kw))
    rn.main(["KBIS", "N0B", "--panel", "--smooth"])
    assert seen["smooth"] is True
    rn.main(["KBIS", "N0B", "--panel"])
    assert seen["smooth"] is False


def test_a_frames_layers_are_pruned_with_it(tmp_path):
    import time as _t
    d = str(tmp_path)
    old = [os.path.join(d, f"k_n0b_{k:04d}_w.png") for k in range(3)]
    for k, p in enumerate(old):
        for q in (p, p[:-4] + ".clear.png", p[:-4] + ".idx.png"):
            open(q, "wb").close()
            os.utime(q, (_t.time() - 100 + k, _t.time() - 100 + k))
    rn._prune_cache(d, keep=2, suffix=".png")
    left = sorted(os.listdir(d))
    assert "k_n0b_0000_w.png" not in left
    assert not any(f.startswith("k_n0b_0000") for f in left), left
    assert len(left) == 6, "layers counted as frames"


def test_panel_frames_carry_layers_that_register(tmp_path, monkeypatch):
    """A layered render: the echo-free frame and the index are the frame's
    own size, and the index is empty wherever the frame has no echo."""
    import numpy as np
    from PIL import Image
    import nexrad_tools as nt
    data = np.ma.array(np.tile(np.linspace(-20, 60, 40), (36, 1)))
    monkeypatch.setattr(rn, "read_level3", lambda _p: dict(
        kind="radial", az=np.linspace(0, 360, 37), rng=np.linspace(0, 200, 41),
        data=data, rf=None, valid=None, el=0.5, lat=None, lon=None,
        vcp=212, op_mode=2))
    monkeypatch.setenv("FB_NO_TOPO", "1")
    frame = str(tmp_path / "f.png")
    rn.render_ppi("x.nids", "KHTX", "N0B", frame, wwa=False, counties=False,
                  view_km=300, aspect=2.0, pane_h=300, layers_to=frame)
    clear_p, idx_p = nt.layer_paths(frame)
    F = np.asarray(Image.open(frame).convert("RGB"))
    C = np.asarray(Image.open(clear_p).convert("RGB"))
    I = np.asarray(Image.open(idx_p).convert("L"))
    assert F.shape == C.shape and I.shape == F.shape[:2]
    assert (I > 0).any()
    same = np.all(F == C, axis=2)
    assert (I[same] == 0).mean() > 0.97, "an index where the echo is not"



def test_the_radar_pane_strip_carries_the_house_credit():
    """Evan, 2026-09-22: the bare radar frames carry "Chart by Evan J. Lane ·
    FROSTBYTE" in the strip's cyan. The pane adds it as it PAINTS rather than
    radar_nexrad baking it into the overlay: every frame cached before that
    day holds a caption-only line, and a loop mixing the two would flicker.
    The wording is a copy of fb_banner.LITE_BRAND (fb_banner imports
    matplotlib, which the pane must not pay for); this is what stops it
    drifting."""
    import fb_banner
    import fb_nexrad_view

    assert fb_nexrad_view.CREDIT == fb_banner.LITE_BRAND
    caption = "NEXRAD KHTX · BASE REFLECTIVITY  |  2026-08-06 22:30 UTC"
    line = fb_nexrad_view.credited(caption)
    assert line.startswith(caption) and line.endswith(fb_banner.LITE_BRAND)
    # Said once: a frame whose caption already carries it is left alone.
    assert fb_nexrad_view.credited(line) == line
    # Nothing to say stays nothing -- no credit-only strip on an empty bar.
    assert fb_nexrad_view.credited("") == ""
