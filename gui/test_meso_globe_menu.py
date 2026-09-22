"""The globe's right-click menu: the launcher, reached from the map.

THE PROBLEM THIS PINS. The Mesoanalysis tab was two surfaces doing one
job from opposite ends: Browse showed you the planet, Products made the
files, and the trip between them was a sub-tab flip that lost the very
thing you were looking at. The right-click menu is the merge: point at
the spot, and the menu offers the point's own dossier, a WYSIWYG capture
of exactly the view on screen, and — where a launcher row's product
actually frames the spot — that row's whole catalog, rendered by the
row's own Generate handler so the job, the Saved look and the
Live-figures switch mean exactly what they mean on the row.

Two honesty rules are the things to keep:

  * The menu's catalog IS the row's catalog. Both are built from the same
    _analysis_groups call, and the test pins the menu's copy against the
    row's group combo so a drift is a failure here, not a wrong menu.

  * A point nothing frames says so. The south Atlantic gets no pretend
    region; it gets the capture, which prints what the products cannot.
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
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_mapwin                                            # noqa: E402
import fb_pickmap_data as D                                 # noqa: E402
import frostbyte_gui as G                                   # noqa: E402
from PyQt6.QtWidgets import QApplication                    # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])


@pytest.fixture(scope="module")
def win():
    w = G.WeatherLauncherApp()
    yield w
    w.close()


# ---------------------------------------------------------------------------
# regions_at — which products frame a point
# ---------------------------------------------------------------------------
def test_kansas_is_conus_first_and_never_polar():
    keys = [k for k, _ in D.regions_at(-98.2, 38.6)]
    assert keys[0] == "conus"
    assert "npolar" not in keys and "spolar" not in keys


def test_florida_reads_the_tighter_frame_before_the_basin():
    keys = [k for k, _ in D.regions_at(-79.5, 27.0)]
    assert "conus" in keys and "atl" in keys
    assert keys.index("conus") < keys.index("atl")


def test_greenland_gets_the_sectors_and_the_round_chart():
    assert [k for k, _ in D.regions_at(-40.0, 72.0)] == ["arctic", "npolar"]


def test_the_north_polar_disc_reaches_its_rim_not_its_badge():
    # The N-POLAR chart draws to 50°N; the picker badge sits at 75.5. A
    # point over Denmark is on the disc, whatever the badge latitude says.
    assert "npolar" in [k for k, _ in D.regions_at(10.0, 55.0)]
    assert "npolar" not in [k for k, _ in D.regions_at(10.0, 49.0)]


def test_the_far_south_gets_both_antarctic_frames():
    assert [k for k, _ in D.regions_at(0.0, -75.0)] == \
        ["antarctica", "spolar"]


def test_open_ocean_is_framed_by_nothing():
    assert D.regions_at(-25.0, -30.0) == []


def test_a_wrapped_longitude_still_lands_in_its_box():
    assert "wpac" in [k for k, _ in D.regions_at(360.0 + 140.0, 20.0)]


# ---------------------------------------------------------------------------
# the menu's offer, as data
# ---------------------------------------------------------------------------
def test_the_menu_catalog_is_the_rows_catalog(win):
    for key, (gattr, tattr, _r) in G.WeatherLauncherApp._MESO_MENU_ROWS.items():
        if gattr is None:
            continue
        gcb, tcb = getattr(win, gattr), getattr(win, tattr)
        groups = win._meso_row_groups[key]
        assert [gcb.itemText(i) for i in range(gcb.count())] == list(groups), \
            f"{key}: the menu's groups are not the row's"
        cur = gcb.currentText()
        assert [tcb.itemText(i) for i in range(tcb.count())] == groups[cur], \
            f"{key}: the open group's products are not the row's"


def test_every_browse_parameter_can_be_armed_on_the_products_page(win):
    """🗺 Chart in Products hands the Products page a SUBCOMMAND, and that
    page finds it by walking the region's own catalog for a label that
    maps to it (_meso_product_label). A parameter Browse offers but the
    catalog never names arms nothing and says so -- which is a dead button
    on the panel, not an error anywhere.

    So: every parameter in Browse's two severe tabs is nameable on the
    CONUS row. They are CONUS-engine products (only weather_maps.py draws
    the charts), and CONUS is the row that has to carry them."""
    groups = win._meso_row_groups["conus"]
    cmd_map = dict(G.WeatherLauncherApp._ANALYSIS_CMD)
    cmd_map["Surface Analysis (MSLP)"] = "mslp"
    named = {cmd_map.get(lab) for items in groups.values() for lab in items}
    for tab in ("Thermodynamics", "Wind Shear", "Composite Indices"):
        for label, sub, _engine in dict(fb_mapwin.CATEGORIES)[tab]:
            assert sub in named, (
                f"Browse offers {label!r} ({sub}) with no label on the "
                f"Products page's CONUS catalog to arm it with")


def test_menu_spec_over_kansas_offers_the_conus_catalog(win):
    spec = win._meso_menu_spec({"lat": 38.6, "lon": -98.2})
    assert spec["coords"] == "38.6°N 98.2°W"
    regions = {k: groups for k, _lab, groups in spec["regions"]}
    assert "conus" in regions
    assert [g for g, _ in regions["conus"]] == \
        list(win._meso_row_groups["conus"])
    everything = [it for _g, items in regions["conus"] for it in items]
    assert "Surface Analysis (MSLP)" in everything


def test_menu_spec_over_the_pole_offers_the_flat_round_row(win):
    spec = win._meso_menu_spec({"lat": 82.0, "lon": 0.0})
    regions = {k: groups for k, _lab, groups in spec["regions"]}
    assert "arctic" in regions and "npolar" in regions
    (gname, items), = regions["npolar"]
    assert gname is None and items, \
        "the polar row is one flat combo, and the menu must offer it flat"
    assert items == [win.arc_polar_product.itemText(i)
                     for i in range(win.arc_polar_product.count())]


def test_menu_spec_over_open_ocean_offers_no_regions(win):
    assert win._meso_menu_spec({"lat": -30.0, "lon": -25.0})["regions"] == []


def test_menu_spec_survives_junk_coordinates(win):
    assert win._meso_menu_spec({"lat": "no", "lon": None})["regions"] == []


# ---------------------------------------------------------------------------
# the menu itself
# ---------------------------------------------------------------------------
def test_a_right_click_puts_up_the_menu_not_the_window(win, monkeypatch):
    shown = []
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: shown.append(m))
    win._on_meso_detail({"lat": 38.6, "lon": -98.2})
    assert shown, "the menu never went up"
    texts = [a.text() for a in shown[0].actions() if a.text()]
    assert any("Explain this point" in t for t in texts)
    assert any("Capture this view" in t for t in texts)
    assert "CONUS products" in texts
    assert getattr(win, "_mesoptwin", None) is None, \
        "the dossier must wait to be asked for"


def test_over_open_ocean_the_menu_says_so(win, monkeypatch):
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": -30.0, "lon": -25.0})
    acts = win._meso_ctx_menu.actions()
    note = [a for a in acts if "No regional product frames" in a.text()]
    assert note and not note[0].isEnabled()
    # The point instruments (sounding submenu) travel everywhere; the only
    # submenus an unframed point may carry are theirs, never a region's.
    subs = [a.text() for a in acts if a.menu() is not None]
    assert subs and all("sounding" in t for t in subs), \
        "an unframed point must offer no region submenu"


def test_the_point_instruments_travel_to_every_point(win, monkeypatch):
    """The Skew-T and the meteogram are questions any coordinate can be
    asked — open ocean included — so they ride the menu even where no
    regional product frames the spot."""
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": -30.0, "lon": -25.0})
    texts = [a.text() for a in win._meso_ctx_menu.actions() if a.text()]
    assert any("Create sounding" in t for t in texts)
    assert any("Forecast meteogram" in t for t in texts)


def test_junk_coordinates_offer_no_point_instruments(win, monkeypatch):
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": "no", "lon": None})
    texts = [a.text() for a in win._meso_ctx_menu.actions() if a.text()]
    assert not any("sounding" in t or "meteogram" in t for t in texts)


def test_a_globe_sounding_reads_the_clicked_coordinate(win, monkeypatch):
    """The menu's Skew-T entries hand the click's own lat/lon to the same
    handlers the flat picker maps use — point column and BUFKIT site both."""
    got = []
    monkeypatch.setattr(G.WeatherLauncherApp, "_create_point_sounding_at",
                        lambda self, lat, lon, model=None:
                        got.append(("point", lat, lon, model)))
    monkeypatch.setattr(G.WeatherLauncherApp, "_create_sounding_at",
                        lambda self, lat, lon, model=None:
                        got.append(("site", lat, lon, model)))
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": 38.6, "lon": -98.2})
    snd = next(a for a in win._meso_ctx_menu.actions()
               if a.menu() is not None and "Create sounding" in a.text())
    pt = next(a for a in snd.menu().actions()
              if a.menu() is not None and "At this point" in a.text())
    next(a for a in pt.menu().actions()
         if "Analysis" in a.text()).trigger()
    next(a for a in pt.menu().actions()
         if a.text().startswith("GFS")).trigger()
    site = next(a for a in snd.menu().actions()
                if a.menu() is not None and "BUFKIT" in a.text())
    next(a for a in site.menu().actions()
         if "Analysis" in a.text()).trigger()
    next(a for a in site.menu().actions()
         if a.text() == "NAMM").trigger()
    assert got == [("point", 38.6, -98.2, None),
                   ("point", 38.6, -98.2, "gfs"),
                   ("site", 38.6, -98.2, None),
                   ("site", 38.6, -98.2, "namm")]


def test_a_globe_meteogram_runs_the_forecast_script(win, monkeypatch):
    jobs = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, *a, **kw: jobs.append(cmd))
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": 34.16, "lon": -84.79})
    met = next(a for a in win._meso_ctx_menu.actions()
               if "Forecast meteogram" in a.text())
    met.trigger()
    assert len(jobs) == 1
    assert any("forecast_meteogram" in str(c) for c in jobs[0])
    assert "34.160/-84.790" in jobs[0], \
        "the script must be handed the click's own coordinate"


def test_the_menu_explains_on_request(win, monkeypatch):
    got = []
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_point_dossier",
                        lambda self, d: got.append(d))
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    det = {"lat": 10.0, "lon": -30.0, "obs": {"id": "SHIP"}}
    win._on_meso_detail(det)
    explain = next(a for a in win._meso_ctx_menu.actions()
                   if "Explain" in a.text())
    explain.trigger()
    assert got == [det], "the dossier must get the click's own det back"


def test_the_menu_captures_via_the_panes_own_road(win, monkeypatch):
    called = []
    monkeypatch.setattr(win._meso, "capture_view",
                        lambda: called.append(True))
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": -30.0, "lon": -25.0})
    capture = next(a for a in win._meso_ctx_menu.actions()
                   if "Capture" in a.text())
    capture.trigger()
    assert called


# ---------------------------------------------------------------------------
# a pick renders through the row
# ---------------------------------------------------------------------------
def test_a_menu_pick_runs_the_rows_own_generate(win, monkeypatch):
    jobs = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, **kw: jobs.append(cmd))
    win._meso_menu_generate("atl", "Upper Air", "500 mb Relative Vorticity")
    assert len(jobs) == 1
    assert any("atl_weather_maps" in str(c) for c in jobs[0])
    assert "vort500" in jobs[0]
    assert win.atl_map_group.currentText() == "Upper Air"
    assert win.atl_map_type.currentText() == "500 mb Relative Vorticity", \
        "the row must show what the menu just ran"


def test_a_polar_menu_pick_runs_the_round_chart(win, monkeypatch):
    jobs = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, **kw: jobs.append(cmd))
    label = win.arc_polar_product.itemText(0)
    win._meso_menu_generate("npolar", None, label)
    assert jobs and any("arctic_polar" in str(c) for c in jobs[0])
    assert label in jobs[0]


def test_an_unknown_key_runs_nothing(win, monkeypatch):
    jobs = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, **kw: jobs.append(cmd))
    win._meso_menu_generate("atlantis", "Surface", "Surface Analysis (MSLP)")
    assert jobs == []


def test_a_label_the_row_lost_refuses_rather_than_renders(win, monkeypatch):
    """A menu that renders a DIFFERENT product than it named is worse than
    one that says it cannot — the wrong-chart failure has no symptom."""
    jobs = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, **kw: jobs.append(cmd))
    win._meso_menu_generate("eu", "Upper Air", "Not A Product Anywhere")
    assert jobs == []
    assert win.eu_map_type.currentText() != "Not A Product Anywhere"


# ---------------------------------------------------------------------------
# the bridges
# ---------------------------------------------------------------------------
def test_open_row_lands_on_the_products_row(win):
    win._meso_open_row("eu")
    sub = win.meso_subtabs
    assert win._sub_tab_name(sub, sub.currentIndex()) == "Products"
    assert win._armed_region == "eu"


def test_capture_refuses_without_the_globe_on_screen(win):
    p = fb_mapwin.MesoPanel(win, win._mapwin_script, lambda *a: None)
    try:
        assert p.capture_view() is False
        assert "chart" in p.status.text().lower()
    finally:
        p.deleteLater()


def test_capture_rides_the_saves_own_road(win, monkeypatch):
    """capture_view is 💾 Save-on-Minimal's road with a menu on the front:
    the same _keep_globe_preview, labeled for the checked product."""
    p = fb_mapwin.MesoPanel(win, win._mapwin_script, lambda *a: None)
    try:
        kept = []
        monkeypatch.setattr(p, "_showing_globe", lambda: True)
        monkeypatch.setattr(p, "_keep_globe_preview",
                            lambda label: kept.append(label))
        assert p.capture_view() is True
        assert kept and kept[0].endswith("— globe view")
        checked = p._checked()
        assert checked is not None and checked.text() in kept[0]
    finally:
        p.deleteLater()


# ---------------------------------------------------------------------------
# the discussions under the click
# ---------------------------------------------------------------------------
_MD = {"k": "md", "num": "2197", "label": "MD 2197",
       "pid": "202609021251-KWNS-ACUS11-SWOMCD", "conf": 40,
       "concerning": "SEVERE POTENTIAL...WATCH POSSIBLE"}


def test_a_click_inside_a_discussion_offers_to_read_it(win, monkeypatch):
    """The globe hands over IDENTITY (which MDs cover the point -- see
    meso_globe's discussionsAt); the menu turns each into an offer to read
    the document, worded by the office that wrote it. One that shipped
    without a product id has nothing to fetch, so it gets no entry rather
    than an entry that opens an empty window."""
    monkeypatch.setattr(G.WeatherLauncherApp, "_meso_menu_show",
                        lambda self, m: None)
    win._on_meso_detail({"lat": 38.6, "lon": -98.2,
                         "mds": [_MD,
                                 {"k": "mpd", "num": "1175", "pid": "x-y-z",
                                  "concerning": "HEAVY RAINFALL"},
                                 {"k": "md", "num": "9999"}]})
    acts = [a for a in win._meso_ctx_menu.actions()
            if "Read " in (a.text() or "")]
    assert len(acts) == 2, [a.text() for a in acts]
    assert "SPC MD 2197" in acts[0].text()
    assert "WPC MPD 1175" in acts[1].text()
    assert "Severe potential" in acts[0].toolTip()
    win._on_meso_detail({"lat": 38.6, "lon": -98.2})
    assert not [a for a in win._meso_ctx_menu.actions()
                if "Read " in (a.text() or "")]


def test_reading_a_discussion_is_verbatim_and_attributed(win, monkeypatch):
    """The window is the storm discussions' own -- fixed-width, titled by
    the product, sourced to the office -- and the words are wwa_overlay's
    keyless IEM fetch, never a summary."""
    import wwa_overlay
    asked = []
    monkeypatch.setattr(wwa_overlay, "fetch_nws_text",
                        lambda pid, **kw: asked.append(pid) or
                        "Mesoscale Discussion 2197\nDISCUSSION...words")
    monkeypatch.setattr(G.WeatherLauncherApp, "_run_ai",
                        lambda self, fn, done: done(fn()))
    win._meso_read_discussion(dict(_MD))
    assert asked == [_MD["pid"]]
    w = win._stormtextwin
    assert w._tabs.count() == 1 and w._tabs.tabText(0) == "MD 2197"
    assert "DISCUSSION...words" in w._tabs.widget(0).toPlainText()
    assert "Mesoscale Discussion 2197" in w._head.text()
    assert "SPC" in w._sub.text()


def test_a_dead_text_fetch_says_so_instead_of_an_empty_window(win,
                                                              monkeypatch):
    import wwa_overlay
    monkeypatch.setattr(wwa_overlay, "fetch_nws_text", lambda pid, **kw: "")
    monkeypatch.setattr(G.WeatherLauncherApp, "_run_ai",
                        lambda self, fn, done: done(fn()))
    win._meso_read_discussion(dict(_MD))
    w = win._stormtextwin
    assert w._tabs.count() == 0
    assert "Could not reach" in w._sub.text()
