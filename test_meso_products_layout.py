"""The Mesoanalysis Products view: controls in a column, region map beside.

Same idea as the specialty rail, deliberately not the same width. These rows
are 460–776px wide against a specialty row's ~250, so they get a column sized
to the widest of them rather than the 268px one — a rail that wraps the CONUS
row into a stack has not made anything easier to read.
"""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtWidgets import QApplication, QPushButton          # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(app):
    w = G.WeatherLauncherApp()
    yield w
    w.close()


def _products(win):
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index("Products"))
    QApplication.processEvents()
    return sub.currentWidget()


def _toggle(page):
    btns = [b for b in page.findChildren(QPushButton)
            if b.text() in ("Hide map", "Show map")]
    assert btns, "no map toggle on the Products view"
    return btns[0]


def test_the_map_sits_beside_the_controls(win):
    _products(win)
    assert win._meso_map_host is not None
    assert win._region_map.parentWidget() is not None
    # The picker is inside the host, not stacked above the rows.
    assert win._meso_map_host.findChildren(type(win._region_map))


def test_the_column_fits_the_widest_row(win):
    """CONUS carries a sector combo, an archive button, both pickers and
    Generate/Find/Save. If the column is narrower than that row, those three
    buttons fall off the edge of a pane whose horizontal scrollbar is off —
    a control you cannot reach and cannot scroll to."""
    _products(win)
    widest = max(cw.sizeHint().width()
                 for cw, _f in win._region_rows.values())
    assert widest <= win._MESO_RAIL_W, (
        f"widest region row is {widest}px, column is {win._MESO_RAIL_W}px")


def test_the_pane_actually_claims_its_width(win):
    """setWidgetResizable(True) sizes the CHILD to the viewport, so the
    scroller's own hint says nothing about how wide the rows are. Left to the
    layout it was handed ~615px and clipped CONUS."""
    _products(win)
    assert win._meso_products_scroll.width() == win._MESO_RAIL_W


def test_the_grid_stacks_into_one_column(win):
    """Two-up is right across a whole tab and wrong in an 860px column,
    where the second column would be off the edge."""
    _products(win)
    assert win._meso_grid_cols == 1


def test_hiding_the_map_restores_the_two_up_grid(win):
    """The whole tab back, laid out the way it was written for."""
    page = _products(win)
    tog = _toggle(page)
    assert not win._meso_map_host.isHidden()
    tog.click()
    QApplication.processEvents()
    assert win._meso_map_host.isHidden()
    assert win._meso_grid_cols == 2, "a full-width page wants both columns"
    assert win._meso_products_scroll.maximumWidth() > win._MESO_RAIL_W
    assert tog.text() == "Show map"
    tog.click()
    QApplication.processEvents()
    assert not win._meso_map_host.isHidden()
    assert win._meso_grid_cols == 1
    assert win._meso_products_scroll.width() == win._MESO_RAIL_W
    assert tog.text() == "Hide map"


def test_the_toggle_survives_repetition(win):
    page = _products(win)
    tog = _toggle(page)
    for _ in range(4):
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 2
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 1


def test_every_region_row_survives_the_restack(win):
    """The grid is re-laid by reading placements back and replaying them. If
    that dropped a cell, a region would simply vanish from the launcher."""
    _products(win)
    for key, (cw, _focus) in win._region_rows.items():
        assert cw.parentWidget() is not None, key
        assert win._meso_region_grid.indexOf(cw) >= 0, key


def test_the_sections_still_introduce_their_own_regions(win):
    """A divider spans the full width; restacking must not leave one
    stranded mid-row, captioning the wrong half of the catalogue."""
    _products(win)
    grid = win._meso_region_grid
    spans = []
    for i in range(grid.count()):
        w = grid.itemAt(i).widget()
        if w is None:
            continue
        r, c, _rs, cs = grid.getItemPosition(i)
        if cs >= 1 and c == 0:
            spans.append((r, cs, w))
    assert spans, "no cells found"
    # In one-column mode every cell starts at column 0 and rows are unique.
    rows = [r for r, _cs, _w in spans]
    assert len(rows) == len(set(rows)), "two cells share a row in one-up mode"


def test_the_browse_view_is_untouched(win):
    """Browse is already a big map with its own parameter wall — it was
    never the view this was about."""
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    assert names == ["Browse", "Products"]
    assert getattr(win, "_meso", None) is not None


def test_the_regional_maps_alias_still_lands_on_products(win):
    """_goto_tab("Regional Maps") is the alias every reveal closure and polar
    shortcut calls. It does setCurrentWidget(_meso_products_page) — and once
    the split made the page and the scroller different widgets, handing it
    the scroller matched no tab and silently did nothing."""
    win.meso_subtabs.setCurrentIndex(0)                 # park on Browse
    win._goto_tab("Regional Maps")
    QApplication.processEvents()
    assert win.meso_subtabs.currentWidget() is win._meso_products_page
    assert win._sub_tab_name(win.meso_subtabs) == "Products"


# --------------------------------------------------------------------------
# WHERE A PRODUCT GOES -- which is no longer anywhere on this tab.
#
# It docked into Browse first, on top of the globe, and an emptied deck went
# on sitting there: an inch of dead buttons over "Products will appear here."
# where the earth had been. Evan, 2026-09-09: "we have a products tab for a
# reason. use it," read as the sub-tab beside it -- so the deck moved to the
# Products page's map half, which is the region picker, and Generate covered
# the picker with what it had just made.
#
# The products tab he meant was PREVIEW (2026-09-14: "please bring back my
# preview tab... that is what i meant by this"), a top-level tab that held
# nothing but made things and had been deleted five days earlier. One
# sentence, right both times, pointed at a tab that was not on screen to be
# pointed at. A product has one home now and it is not on this tab at all --
# see test_sky_in_tab.
# --------------------------------------------------------------------------
def _png(tmp_path, name="chart.png"):
    from PyQt6.QtGui import QImage
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(0x203040)
    p = tmp_path / name
    img.save(str(p))
    return str(p)


def test_a_product_takes_neither_half_of_this_tab(win, tmp_path):
    """Launched from Browse, and neither the globe nor the region picker is
    what it lands on: it goes to Preview, and that tab comes up so the run
    still finishes somewhere the reader is looking."""
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index("Browse"))          # launched from Browse
    QApplication.processEvents()
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and pw.parentWidget() is win._preview_view
    assert win._tab_name(win.tabs.currentIndex()) == "Preview", \
        "it finished off-screen"
    assert win._sub_tab_name(sub) == "Browse", "the meso sub-tab was moved"
    assert win._meso is not None and not win._meso.isHidden()
    assert not win._meso_map_host.isHidden(), "the picker was hidden"
    pw.clear_all()                                      # tidy: give it back
    QApplication.processEvents()
    assert not pw.docked


def test_the_deck_bar_fits_whatever_it_is_sitting_in(win, tmp_path):
    """Eleven buttons at their minimum widths need ~1090px, and the layout
    does not refuse to overflow — it put the jump box UNDER ✨ Explain, arrow
    and all. So the words come off below that width and the glyphs stay.

    The half beside an 860px rail was never anywhere near 1090, which is what
    first caught this; the Preview tab's slot is the whole window and always
    is. So the check runs at both ends -- the slot as it really is, with the
    labels on, and the slot squeezed under the width its words need, with
    them off.
    """
    win.resize(1900, 1040)
    win.show()
    win._route_preview_batch([_png(tmp_path, "fit.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.parentWidget() is win._preview_view
    assert pw.width() >= pw._bar_wide_w, "the tab got narrower than the labels"
    assert not pw._compact, "the bar dropped words it had room for"
    _no_overlap(pw)

    # THE NARROW CASE, driven by squeezing the slot it is already in rather
    # than by sizing a window: the offscreen platform will not reliably hand
    # back a window narrower than the one it just maximised, and re-docking
    # into a stand-in elsewhere gets the deck closed out from under the
    # assertions. The bar answers to the width of whatever it sits in, which
    # is the whole point -- so narrow that, in place.
    slot = win._preview_view
    try:
        slot.setMaximumWidth(1000)
        QApplication.processEvents()
        assert pw.docked, "the squeeze knocked the deck out of the slot"
        assert pw.width() < pw._bar_wide_w, "the slot did not narrow"
        assert pw._compact, "the bar kept labels it has no room for"
        _no_overlap(pw)
        # Compacting is a label change, not a feature change.
        assert pw.explain_btn.toolTip() and pw.dock_btn.toolTip()
    finally:
        slot.setMaximumWidth(16777215)  # QWIDGETSIZE_MAX — Qt's "no maximum"
        QApplication.processEvents()
    pw.clear_all()                      # tidy: leave the slot as we found it
    QApplication.processEvents()


def _no_overlap(pw):
    """The bug itself: every control ends where the next one begins.

    Hidden controls are skipped rather than listed -- a widget the layout is
    not placing keeps whatever geometry it last had, so asserting on ← Map
    (not offered on the products' own tab) would be reading a stale x."""
    row = [w for w in (pw.prev_btn, pw.counter, pw.next_btn, pw.jump,
                       pw.explain_btn, pw.gis_btn, pw.save_one_btn,
                       pw.save_btn, pw.folder_btn, pw.back_btn, pw.dock_btn,
                       pw.close_btn, pw.clear_btn) if not w.isHidden()]
    for a, b in zip(row, row[1:]):
        assert a.x() + a.width() <= b.x(), \
            f"{a.text()!r} runs into {b.text()!r}"
    assert row[-1].x() + row[-1].width() <= pw.width(), "the bar ran off"


# ---------------------------------------------------------------------------
# The other half of the Mesoanalysis split: Browse keeps the globe, and the
# flat chart is MADE here. That puts two things on this page that were not
# here before -- a row for the whole planet, and COD's model menu.
# ---------------------------------------------------------------------------
def test_the_whole_planet_has_a_row(win, monkeypatch):
    """Browse opens on Global, so the chart it hands over has to have
    somewhere to land. Without this row the handoff for the default region
    had no destination at all."""
    _products(win)
    assert "global" in win._region_rows, "no GLOBAL row on the Products page"
    items = [win.global_map_type.itemText(i)
             for i in range(win.global_map_type.count())]
    assert items, "the GLOBAL row's product menu is empty"

    spawned = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, **k: spawned.append(cmd), raising=False)
    win.global_map_group.setCurrentText("Upper Air")
    win.global_map_type.setCurrentText("300 mb Wind Speed")
    win.on_run_global()
    argv = [str(a) for a in spawned[-1][1:]]
    assert os.path.basename(argv[0]) == "us_weather_maps.py"
    assert argv[1] == "wind300"
    assert argv[2:4] == ["--sector", "global"]


def test_the_model_row_is_a_menu_not_a_dropdown(win):
    """College of DuPage names every model it posts across the page and you
    pick one by clicking it. Ours was a 95px combo you had to open to find out
    what was on offer. The combo is still the VALUE -- the buttons are a view
    of it -- but it is not what you read any more."""
    _products(win)
    assert list(win.fcst_model_rows) == list(win._FCST_MODEL_MAX)
    assert len(win.fcst_model_rows) == 6, "all six models, blend included"
    assert not win.fcst_model.isVisible(), \
        "the old dropdown is still on the row beside its own replacement"

    win.fcst_region.setCurrentText("CONUS")
    win.fcst_model_rows["HRRR"].click()
    assert win.fcst_model.currentText() == "HRRR"
    assert [n for n, b in win.fcst_model_rows.items() if b.isChecked()] == ["HRRR"]
    # A re-click must not empty the menu: setCurrentText on the live value
    # emits nothing, so the button's own toggle would be the last word.
    win.fcst_model_rows["HRRR"].click()
    assert win.fcst_model_rows["HRRR"].isChecked()

    # OCONUS and the whole planet are GFS-only, and a row you can press that
    # the engine will ignore is a lie.
    win.fcst_region.setCurrentText("GLOBAL")
    assert not win.fcst_model_rows["HRRR"].isEnabled()
    assert win.fcst_model.currentText() == "GFS"
    win.fcst_region.setCurrentText("CONUS")


def test_the_blend_resolves_to_a_model_the_engine_knows(win):
    """forecast_maps.py knows five models. "FrostByte Blend" is a RULE for
    choosing one by lead, and it has to become a real --model in argv or the
    engine hears a name it cannot run."""
    assert win._fcst_blend_base(0) == "hrrr"
    assert win._fcst_blend_base(18) == "hrrr", "HRRR posts F018 off every cycle"
    assert win._fcst_blend_base(300) == "gfs", "past every HRRR horizon"
    assert win._FCST_MODEL_MAX[win._FCST_BLEND_LABEL] == 384


def test_browse_arms_this_page_on_what_it_is_looking_at(win):
    """The handoff behind 🗺 Chart in Products: the region's own ANALYSIS
    row, armed on the product Browse has up."""
    ok, why = win._mapwin_in_products("wind300", "Global", None)
    assert ok, why
    assert win.global_map_type.currentText() == "300 mb Wind Speed"

    # A sector comes over as the ENGINE'S key and lands on SPC's label.
    ok, why = win._mapwin_in_products("vort500", "United States", "mw")
    assert ok, why
    assert win.conus_sector.currentText() == "MW"


def test_browse_hands_over_no_forecast_hour():
    """Browse is the analysis only since 2026-09-16 (Evan: "get rid of the
    forecast stuff in the mesoanalysis tab, it takes too long to work"), so
    the handoff has no hour or model to carry and never arms the forecast
    card. The forecast is picked on the model page itself."""
    import inspect
    import frostbyte_gui as G
    params = inspect.signature(G.WeatherLauncherApp._mapwin_in_products) \
        .parameters
    assert list(params) == ["self", "subcommand", "region", "sector",
                            "boxology"]
    assert not hasattr(G.WeatherLauncherApp, "_arm_fcst_row")


def test_browse_carries_boxology_onto_a_thickness_chart(win):
    """Evan, 2026-09-16: "make chart in products carry it". A boxology globe
    handed over used to come out a plain chart, because this page's switch
    sits behind ⚙ Rows and nothing set it. On thickness it now matches
    Browse, on OR off, and the status line says so; on any other product it
    is left alone, since a CAPE handoff must not change the next thickness
    chart."""
    sw = win.regional_boxology
    sw.setChecked(False)
    ok, why = win._mapwin_in_products("thickness", "Global", None,
                                      boxology=True)
    assert ok, why
    assert sw.isChecked(), "Browse's Boxology did not reach the Products row"
    assert "Boxology on" in why, why
    cmd = []
    win._maybe_boxology(cmd, "thickness")
    assert cmd == ["--boxology"], "the armed row would not draw the boxes"

    ok, why = win._mapwin_in_products("thickness", "United States", None,
                                      boxology=False)
    assert ok, why
    assert not sw.isChecked(), "OFF on the globe must arm OFF too"
    assert "Boxology off" in why, why

    sw.setChecked(True)
    ok, why = win._mapwin_in_products("wind300", "Global", None,
                                      boxology=False)
    assert ok, why
    assert sw.isChecked(), "a non-thickness handoff changed the switch"
    assert "Boxology" not in why, why
    ok, why = win._mapwin_in_products("thickness", "Global", None)
    assert ok and sw.isChecked(), "no switch to read must mean hands off"
    sw.setChecked(False)


# ---------------------------------------------------------------------------
# The forecast fan rota
#
# Evan, 2026-09-15: "wire up the background rota to pre-build the fan." COD's
# slider is instant because their hours are already rendered; ours has to make
# them before they are asked for. Every test here is about a way of NOT
# starting a build — which is most of what a rota is.
# ---------------------------------------------------------------------------
@pytest.fixture
def fan(win, monkeypatch, tmp_path):
    """The rota with its lane stubbed. A real _fan_build spawns forecast_maps
    and renders for minutes; nothing in a test suite may do that."""
    import frostbyte_gui as GG
    monkeypatch.setattr(GG, "PREVIEW_ROOT", str(tmp_path / "preview"))
    built = []
    monkeypatch.setattr(win, "_fan_build", lambda spec: built.append(spec),
                        raising=False)
    monkeypatch.setattr(win, "_may_start_lane", lambda *a, **k: True,
                        raising=False)
    monkeypatch.setattr(GG, "_may_start_lane", lambda *a, **k: True)
    win.fan_prebuild_enabled = True
    win._fan_proc = None
    win._fan_seen = (None, 0.0)
    win._fan_fail = {}
    win._runners = set()
    _products(win)
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_anim.setChecked(True)
    win.fcst_step.setCurrentText("6")
    _window(win, 0, 24)
    return win, built


def _window(win, a, b):
    """Place the range slider's handles. RangeSlider publishes get() and
    set_range() (the BOUNDS) but no setter for the handles themselves, and
    where the handles sit is fixture state here, not the thing under test."""
    win.fcst_rng.set_range(0, 384)
    win.fcst_rng._a, win.fcst_rng._b = a, b


def _settle(win):
    """Say the recipe has been sitting still long enough. The rota reads the
    clock, so the test moves the clock rather than sleeping 45 seconds."""
    import time
    win._fan_tick()                              # first look only records it
    key, _at = win._fan_seen
    win._fan_seen = (key, time.time() - GG_SETTLE - 1)


import frostbyte_gui as _G                                     # noqa: E402
GG_SETTLE = _G.FAN_SETTLE_S


def test_the_rota_builds_the_fan_the_card_is_pointed_at(fan):
    win, built = fan
    _settle(win)
    win._fan_tick()
    assert built, "the rota never started the fan the card describes"
    spec = built[-1]
    assert "--animate" in spec["command"]
    assert spec["key"] == win._fcst_anim_spec()[0]["key"]
    assert spec["frames"] >= 2


def test_a_recipe_that_has_not_settled_is_not_built(fan):
    """Pickers move in bursts — a region change repopulates the product menu,
    which moves the product, which re-caps the range. Building on the first of
    those starts a fan for a combination that existed for 40 ms."""
    win, built = fan
    win._fan_tick()                  # first sighting: recorded, not built
    assert not built
    win._fan_tick()                  # still inside the settle window
    assert not built


def test_the_background_never_races_the_person_at_the_desk(fan):
    win, built = fan
    _settle(win)
    win._runners = {object()}        # a run of the user's own is in flight
    win._fan_tick()
    assert not built, "the rota started a build beside the user's own run"
    win._runners = set()
    win._fan_tick()
    assert built


def test_one_fan_at_a_time_and_the_switch_means_off(fan):
    win, built = fan
    _settle(win)
    win._fan_proc = object()         # a lane already in hand
    win._fan_tick()
    assert not built
    win._fan_proc = None

    win.fan_prebuild_enabled = False
    win._fan_tick()
    assert not built, "off did not mean off"
    win.fan_prebuild_enabled = True
    win._fan_tick()
    assert built


def test_the_rota_does_not_wait_on_a_radio_nobody_touches(fan):
    """It used to sit out unless the Output row's radio was on Browse hours —
    a control the model page does not use and most people never touch, so the
    rota was off by default in the one place it was meant to be working.
    Evan, 2026-09-15: "can you please make them load automatically. i
    shouldn't have to tell you this."""
    win, built = fan
    win.fcst_still.setChecked(True)
    _settle(win)
    win._fan_tick()
    assert built, "the rota is still gated on the still/browse radio"


def test_the_background_will_not_spend_an_afternoon_unasked(fan):
    """0-384 at 3 h is 129 charts. A person who really wants that can press
    Generate and watch the Jobs dock count it down."""
    win, built = fan
    win.fcst_step.setCurrentText("1")
    _window(win, 0, 384)
    _settle(win)
    win._fan_tick()
    assert not built
    spec, _why = win._fcst_anim_spec()
    assert spec["frames"] > _G.FAN_MAX_FRAMES
    win.fcst_step.setCurrentText("6")
    _window(win, 0, 24)
    _settle(win)
    win._fan_tick()
    assert built


def test_a_whole_fan_is_not_built_again_and_is_served_without_a_render(
        fan, tmp_path):
    win, built = fan
    spec = _build_fan(win, tmp_path, len(win._fcst_anim_spec()[0]["hours"]),
                      name="anim_whole")
    _settle(win)
    win._fan_tick()
    assert not built, "the rota rebuilt a fan that was already whole"

    # ...and Generate serves it instead of spawning.
    served, spawned = [], []
    win._on_anim_result = lambda *a, **k: served.append(a)
    win._spawn_job = lambda *a, **k: spawned.append(a)
    win.on_run_fcst()
    assert served and not spawned, "a whole fan still paid for a render"
    assert served[0][1] == spec["frames"]


def test_a_part_built_fan_keeps_being_filled_in(fan, tmp_path):
    """The reason the index is hour-by-hour: a 129-chart fan lands in pieces,
    and the rota has to know which hours are still missing rather than seeing
    one folder and calling it done."""
    win, built = fan
    spec = _build_fan(win, tmp_path, 4, name="anim_part")
    _settle(win)
    win._fan_tick()
    assert built, "the rota stopped on a fan that was only part built"
    piece = built[-1]
    assert piece["hours"][0] == spec["hours"][4], \
        "it did not pick up where the built hours stop"
    assert len(piece["hours"]) <= _G.FAN_CHUNK

    # Generate must NOT serve a fan with holes in it as an animation.
    served, spawned = [], []
    win._on_anim_result = lambda *a, **k: served.append(a)
    win._spawn_job = lambda *a, **k: spawned.append(a)
    win.on_run_fcst()
    assert spawned and not served, "a fan with gaps was served as whole"


def test_a_stale_fan_is_rebuilt_and_a_vanished_one_is_forgotten(fan, tmp_path):
    """Two ways an index entry stops being true: the model posted a new cycle,
    and the three-day preview sweep took the folder. An entry is a claim, not
    a promise."""
    import time
    win, built = fan
    spec = _build_fan(win, tmp_path, len(win._fcst_anim_spec()[0]["hours"]),
                      name="anim_old")
    d = tmp_path / "preview" / "forecast_maps" / "20260915" / "anim_old"
    assert win._fan_lookup(spec["key"])

    # Older than the model's own cadence.
    idx = win._fan_index()
    idx[spec["key"]]["built"] = time.time() - win._fan_refresh_s() - 60
    import json as _json
    with open(win._fan_index_path(), "w", encoding="utf-8") as f:
        _json.dump(idx, f)
    assert win._fan_lookup(spec["key"]) is None
    _settle(win)
    win._fan_tick()
    assert built, "a stale fan was not rebuilt"

    # Swept away.
    _build_fan(win, tmp_path, 4, name="anim_old")
    import shutil as _shutil
    _shutil.rmtree(d)
    assert win._fan_lookup(spec["key"]) is None


def test_a_failed_recipe_sits_out_instead_of_winning_every_slot(fan):
    import time
    win, built = fan
    spec, _why = win._fcst_anim_spec()
    win._fan_fail = {spec["key"]: (1, time.time() + 3600)}
    _settle(win)
    win._fan_tick()
    assert not built
    win._fan_fail = {}
    win._fan_tick()
    assert built


def test_a_hand_built_fan_files_under_the_same_recipe(fan):
    """The rota has no private store. A cache only half the app can see is a
    cache that rebuilds what the other half just made."""
    win, built = fan
    spec, _why = win._fcst_anim_spec()
    assert win._fan_lookup(spec["key"]) is None
    import inspect
    src = inspect.getsource(win.__class__._on_anim_result)
    assert "_fan_register(" in src, \
        "a run the user launched no longer files its fan"


def test_the_rota_writes_into_the_scratch_and_not_your_output_folder(win,
                                                                    monkeypatch):
    """The bug this catches has no error and no symptom until you open your
    output folder: a background rota filing sixty-five charts you never asked
    for beside the ones you kept on purpose. Everything the GUI runs goes to
    the preview scratch first and 💾 Save is what promotes it; a raw lane has
    to say so itself, because ScriptRunner is what usually says it."""
    import frostbyte_gui as GG
    seen = {}
    monkeypatch.setattr(
        GG, "_start_lane",
        lambda proc, program, args=None, env=None, **k: seen.update(
            program=program, args=list(args or []), env=dict(env or {})))
    _products(win)
    win.fcst_anim.setChecked(True)
    spec, why = win._fcst_anim_spec()
    assert spec is not None, why
    win._fan_build(spec)
    win._fan_proc = None                    # nothing really started
    assert seen, "the fan lane never reached _start_lane"
    assert seen["env"].get("FROSTBYTE_OUTPUT") == GG.PREVIEW_ROOT, \
        "the rota was about to write into the real output tree"
    assert "--animate" in seen["args"]


# ---------------------------------------------------------------------------
# The model page (fb_codmodels), in the half the region map had to itself.
#
# Evan, on a screenshot of weather.cod.edu/forecast: "it should look like
# this", and then, circling this half of the tab: "it has room for it here."
#
# The rule that holds the page together is that it owns NO STATE: every control
# is a second view of the Products card beside it, so the fan rota, Generate
# and this page cannot end up describing three different charts.
# ---------------------------------------------------------------------------
@pytest.fixture
def page(win, monkeypatch, tmp_path):
    import frostbyte_gui as GG
    if getattr(win, "model_browser", None) is None:
        pytest.skip("fb_codmodels not importable in this environment")
    monkeypatch.setattr(GG, "PREVIEW_ROOT", str(tmp_path / "preview"))
    # THE LANE IS STUBBED. Picking a product on the page re-aims the rota at
    # it (see _fan_aim), so without this every click in this file would spawn
    # a real forecast_maps render that outlives pytest — the hazard this
    # suite has been bitten by before.
    monkeypatch.setattr(win, "_fan_build", lambda spec: None, raising=False)
    _products(win)
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_anim.setChecked(True)
    win.fcst_step.setCurrentText("6")
    _window(win, 0, 48)
    win.model_browser.refresh()
    return win, win.model_browser


def _build_fan(win, tmp_path, n, name="anim_test"):
    """Put the first `n` of the current recipe's hours on disk, the way one
    piece of a rota build lands. The hours are read off the COMMAND, so the
    fake has to carry the command for the slice it is pretending to be."""
    spec, why = win._fcst_anim_spec()
    assert spec is not None, why
    hours = spec["hours"][:n]
    piece, why = win._fcst_anim_spec(a=hours[0], b=hours[-1])
    assert piece is not None, why
    d = tmp_path / "preview" / "forecast_maps" / "20260915" / name
    d.mkdir(parents=True, exist_ok=True)
    from PyQt6.QtGui import QImage
    for i in range(n):
        img = QImage(24, 16, QImage.Format.Format_RGB32)
        img.fill(0x100000 * (i + 1))
        assert img.save(str(d / f"frame_{i:03d}.png"))
    win._fan_register(spec["key"], str(d), 8, command=piece["command"])
    return spec


def test_the_page_owns_no_state_of_its_own(page):
    """Clicking a model or a parameter here moves the CARD. A page with its
    own private model would be a page showing hours nothing is pre-building."""
    win, mb = page
    mb._pick_model("HRRR")
    assert win.fcst_model.currentText() == "HRRR"
    assert mb.model_lab.text() == "HRRR"
    mb._pick_model("GFS")

    groups = win._fcst_groups("CONUS")
    cat = "Upper Air"
    label = groups[cat][0]
    mb._pick_param(cat, label)
    assert win.fcst_map_type.currentText() == label
    assert win.fcst_map_group.currentText() == cat


def test_the_hour_grid_is_the_fan_and_says_what_is_built(page, tmp_path):
    """The lit squares ARE the loading bar COD draws over its image, moved
    somewhere you can read it before you click."""
    win, mb = page
    assert mb._hours() == [0, 6, 12, 18, 24, 30, 36, 42, 48]
    mb.refresh()
    assert not any(b.isEnabled() for b in mb._hour_btns.values()), \
        "nothing is built, yet an hour offered itself as clickable"
    assert "press" in mb.extent.text().lower()

    _build_fan(win, tmp_path, 6)
    mb.refresh()
    lit = sorted(h for h, b in mb._hour_btns.items() if b.isEnabled())
    assert lit == [0, 6, 12, 18, 24, 30]
    assert not mb._hour_btns[36].isEnabled()
    assert "6 of 9" in mb.extent.text()
    # The strip names the product once, beside the hour — the count lives in
    # the extent line next to it, not in a second header of its own. There is
    # ONE hour control on this page now; see _build_framebar.
    assert mb.hour_head.text() == win.fcst_map_type.currentText()
    assert not hasattr(mb, "_hour_grid"), \
        "the rail grew its own hour grid back beside the strip"


def test_clicking_an_hour_shows_it_and_the_transport_walks_the_built_ones(
        page, tmp_path):
    win, mb = page
    _build_fan(win, tmp_path, 6)
    mb.refresh()
    mb.show_hour(18)
    assert mb._hour == 18 and mb.hour_box.text() == "F018"
    # The pane is a browser page where QtWebEngine is available and a scaled
    # pixmap where it is not; both are real, so the check is that SOMETHING
    # took the frame rather than which of the two did.
    assert (mb.web is not None) or mb._pix is not None, \
        "the frame never reached the stage"

    mb._step(+1)
    assert mb._hour == 24
    mb._step(-1)
    assert mb._hour == 18
    mb._end(True)
    assert mb._hour == 30, "the last BUILT hour, not the last hour of the fan"
    mb._end(False)
    assert mb._hour == 0
    # An unbuilt hour is not somewhere the page will go.
    mb.show_hour(42)
    assert mb._hour == 0


def test_changing_the_product_changes_the_fan_under_the_page(page, tmp_path):
    """The recipe follows the pickers, so a different parameter is a different
    fan — and its hours are unbuilt until that one is built too."""
    win, mb = page
    _build_fan(win, tmp_path, 6)
    mb.refresh()
    assert mb._frames, "the built fan did not reach the page"
    groups = win._fcst_groups("CONUS")
    other = next(l for l in groups["Upper Air"]
                 if l != win.fcst_map_type.currentText())
    mb._pick_param("Upper Air", other)
    assert not mb._frames, "a different product served the old product's fan"


def test_build_goes_through_the_rotas_own_lane(page, monkeypatch):
    """Not a second way to render. The same lane, so pressing it while the
    background is working is a sentence rather than a duplicate build."""
    win, mb = page
    started = []
    monkeypatch.setattr(win, "_fan_build", lambda spec: started.append(spec),
                        raising=False)
    win._fan_proc = None
    mb._build_fan()
    assert started and "--animate" in started[0]["command"]

    # Pressing it while the SAME product is building is a sentence, not a
    # duplicate render.
    started.clear()
    win._fan_proc = object()
    win._fan_spec = {"key": win._fcst_anim_spec()[0]["key"], "label": "x"}
    mb._build_fan()
    assert not started, "it started a second build beside the rota's"
    assert "already building" in mb.extent.text()

    # Pressing it while some OTHER product is building takes the lane: asking
    # for this one is asking for this one.
    started.clear()
    win._fan_proc = object()
    win._fan_spec = {"key": "some other product", "label": "other"}
    mb._build_fan()
    assert started, "the press was refused on behalf of a chart not on screen"
    win._fan_proc = None
    win._fan_spec = None


def test_the_two_halves_trade_places_without_a_third_sub_tab(page):
    win, mb = page
    win._show_model_browser(False)
    assert not mb.isVisible() or win._mb_map_btn.isChecked()
    win._show_model_browser(True)
    assert win._mb_page_btn.isChecked()


def test_nothing_on_the_page_outgrows_the_rail(page):
    """Same invariant, same reason as the mesoanalysis rail: the column is
    fixed and does not scroll sideways, so one long product label would clip
    every row in it at once."""
    import fb_codmodels
    win, mb = page
    inner = mb._rail.widget()
    assert inner.maximumWidth() <= fb_codmodels.RAIL_W
    for label, b in mb._param_btns.items():
        assert b.minimumSizeHint().width() <= fb_codmodels.RAIL_W, label


def test_there_is_exactly_one_place_to_pick_a_product(page):
    """Evan, 2026-09-15: "there's NO REASON for TWO PLACES to select what
    product you want. COMBINE THE TWO." The launcher column held a group +
    product combo per region, beside a page offering the same catalogue. The
    rows are still the state and the handlers — they are just not a second
    picker on screen."""
    win, mb = page
    sc = getattr(win, "_meso_products_scroll", None)
    assert sc is not None
    assert not sc.isVisible(), "the second product picker is still on screen"
    # ...and picking here IS picking there, which is what makes one enough.
    groups = win._fcst_groups("CONUS")
    label = groups["Upper Air"][1]
    mb._pick_param("Upper Air", label)
    assert win.fcst_map_type.currentText() == label


def test_the_page_cannot_outgrow_the_screen(page):
    """The regression that cost the window its maximize button: the panel's
    bars did not wrap, so the WINDOW's minimum width went to 1976 on a 1920
    screen and the window manager dropped the button. Nothing here may demand
    more than the rail plus a little."""
    import fb_codmodels
    win, mb = page
    assert mb.minimumSizeHint().width() <= fb_codmodels.RAIL_W + 420, \
        f"the model page wants {mb.minimumSizeHint().width()}px of minimum"
    assert mb.stage.minimumSizeHint().width() < 300, \
        "the stage's message is demanding width again — wordWrap it"


def test_the_mode_switch_changes_the_catalogue_and_the_handler(page):
    win, mb = page
    mb._pick_mode("Analysis")
    assert mb._mode == "Analysis"
    assert mb._strip.isHidden(), "the hour strip belongs to Forecast"
    # The handlers are wrapped for the recents ledger, so identity is the
    # honest check, not __name__.
    g, t, run = mb._row()
    assert run is not None
    assert t is win.conus_map_type and g is win.conus_map_group, \
        "Analysis did not stand on the region's own launcher row"
    mb._pick_mode("Forecast")
    g, t, run = mb._row()
    assert t is win.fcst_map_type and g is win.fcst_map_group
    assert not mb._strip.isHidden()


def test_the_rota_builds_the_product_you_picked_not_the_one_you_left(page,
                                                                    monkeypatch):
    """Evan, 2026-09-15: "it shouldn't load ALL products. it should load the
    product selected like college of dupage does (again)."

    What he was watching: he clicked a new product and the page said "already
    building" while the rota ground on through the PREVIOUS one's hours. From
    the desk that is the app loading some other chart than the one selected.
    A deliberate pick re-aims the rota — it spends the settle (which is there
    for picker bursts, not clicks) and takes the lane off the product you just
    left. The pieces that product already filed keep; only the piece in flight
    is dropped."""
    win, mb = page
    started = []

    class _Proc:
        def __init__(self): self.killed = False
        def kill(self): self.killed = True
        def deleteLater(self): pass

    def _build(piece):
        started.append(piece)
        win._fan_proc = _Proc()
        win._fan_spec = piece
    monkeypatch.setattr(win, "_fan_build", _build, raising=False)
    win._fan_proc = None
    win._runners = set()
    win.fan_prebuild_enabled = True

    groups = win._fcst_groups("CONUS")
    first = groups["Upper Air"][0]
    mb._pick_param("Upper Air", first)
    assert started, "picking a product did not aim the rota at it"
    assert first in started[-1]["label"]
    left = win._fan_proc

    second = "Surface Forecast (MSLP)"
    mb._pick_param("Surface", second)
    assert left.killed, "the old product kept the lane after you moved on"
    win._fan_done(started[-1], 9)          # what the kill fires
    assert second in started[-1]["label"], \
        "the rota did not follow the selection"
    # ...and a dropped piece is not booked as a failure: nothing misbehaved.
    assert not win._fan_fail.get(started[0]["key"]), \
        "changing your mind cooled down a product that never failed"


def test_a_range_is_a_request_not_a_promise(fan, tmp_path):
    """Evan, 2026-09-16: "its not loading past 213 hours."

    Ask GFS for 216-249 at three hours and it returns TEN frames, not twelve:
    216…240 on the 3-hourly ladder, then 252, because past F240 the model posts
    every twelve. The frames are frame_000.png upward with nothing in them
    about time, so the hours have to come from the engine's own account of what
    it rendered. Pairing them positionally with the hours that were ASKED for
    would put the wrong time on the wrong chart; refusing to pair them at all —
    which is what the code did — filed nothing and left the rota re-running the
    same chunk for ever, which is what stopped the fan dead at F213."""
    win, _built = fan
    d = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_short"
    d.mkdir(parents=True)
    from PyQt6.QtGui import QImage
    for i in range(10):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x101010 * (i + 1))
        assert img.save(str(d / f"frame_{i:03d}.png"))
    cmd = ["py", "forecast_maps.py", "mslp", "--model", "gfs",
           "--fhr", "216-249/3", "--animate", "--fps", "2"]
    asked = list(range(216, 250, 3))
    made = [216, 219, 222, 225, 228, 231, 234, 237, 240, 252]
    key = _G.fan_key(cmd)
    win._fan_register(key, str(d), 2, command=cmd, hours=made, asked=asked)

    rec = win._fan_lookup(key)
    assert sorted(rec["hours"]) == made
    # The last frame is F252, not whatever the asked-for ladder had there.
    assert rec["hours"][252].endswith("frame_009.png")
    assert rec["skip"] == {243, 246, 249}, \
        "hours the model refused were not remembered, so the rota will ask again"

    # ...and with no account from the engine, nothing is filed rather than
    # something mislabelled. That is the safe half of the old behaviour and it
    # stays; what changed is that the rota no longer RELIES on it.
    d2 = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_blind"
    d2.mkdir(parents=True)
    for i in range(10):
        (d2 / f"frame_{i:03d}.png").write_bytes(b"\x89PNG")
    win._fan_register("blind key", str(d2), 2, command=cmd)
    assert win._fan_lookup("blind key") is None


def test_the_rota_stops_asking_for_hours_the_model_will_not_post(fan, tmp_path):
    """The other half of the stall: without a memory of what came back empty,
    the next piece starts at the same missing hour every time."""
    win, built = fan
    spec, _why = win._fcst_anim_spec()
    hours = spec["hours"]
    assert len(hours) >= 5, "the fixture's window is too short to test this"
    d = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_gap"
    d.mkdir(parents=True)
    from PyQt6.QtGui import QImage
    for i in range(2):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x202020)
        assert img.save(str(d / f"frame_{i:03d}.png"))
    # Two hours came back for a four-hour ask; two are simply not posted.
    win._fan_register(spec["key"], str(d), 8, command=spec["command"],
                      hours=hours[:2], asked=hours[:4])
    warm = win._fan_lookup(spec["key"])
    assert warm["skip"] == set(hours[2:4])

    piece = win._fan_next_piece(spec)
    assert piece is not None, "the rota thought a part-built fan was whole"
    assert piece["hours"][0] == hours[4], \
        "the rota went back for hours the model had already declined"


# ---------------------------------------------------------------------------
# The sliding bar
# ---------------------------------------------------------------------------
def test_the_sliding_bar_snaps_to_hours_that_exist(app):
    """COD's bar is a readout as much as a control: the track fills as the run
    loads. Dragging it lands on a BUILT hour — landing on one that is not built
    would be asking the pane to show nothing — and never on an hour the model
    does not post."""
    import fb_codmodels as C
    bar = C.HourBar()
    bar.resize(600, 22)
    hours = list(range(0, 385, 3))
    built = set(range(0, 241, 3)) | {252, 264, 276, 288, 300, 312,
                                     324, 336, 348, 360, 372, 384}
    skip = {h for h in hours if h > 240 and h not in built}
    bar.set_state(hours, built, skip, 0)

    seen = []
    bar.picked.connect(seen.append)
    for x in (600, 300, 12):
        bar._seek(x)
    assert seen[0] == 384, "the right-hand end is the last hour of the run"
    assert seen[-1] == 0
    assert all(h in built for h in seen)
    assert not (set(seen) & skip)

    # Nothing built: the bar is a readout of an empty run and moves nothing.
    bar.set_state(hours, set(), skip, None)
    seen.clear()
    bar._seek(300)
    assert seen == []


def test_the_bar_sets_no_floor_for_the_window(app):
    """It is the one control on the strip that can be any width, so it is the
    one that must not have a minimum — see the maximize button this cost once
    already."""
    import fb_codmodels as C
    bar = C.HourBar()
    assert bar.minimumWidth() == 0
    assert bar.minimumSizeHint().width() <= 1
    assert bar.sizeHint().width() > 200, "…but it should still PREFER to be wide"


# ---------------------------------------------------------------------------
# Picking a model RUN
# ---------------------------------------------------------------------------
def test_the_run_picker_pins_a_cycle_and_changes_the_recipe(page):
    """Evan, 2026-09-16: "I'd like to be able to select different model runs
    like I can in other parts of the app."

    The card has had this control behind a ⟳ for a long time; the page showed
    the run as a READ-ONLY line. It is a picker now, mirroring the card's combo
    — one run state, not two — and a pinned cycle is part of the recipe, so the
    rota builds THAT cycle's hours rather than going on filling the last one."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    mb.refresh()
    assert mb.run_cb.isEnabled()

    # The launcher fills its combo off the UI thread; stand in for the landing.
    win._fcst_run_stamps = {"06Z Tue 15 Sep": "2026091506",
                            "00Z Tue 15 Sep": "2026091500"}
    win.fcst_run.blockSignals(True)
    win.fcst_run.clear()
    win.fcst_run.addItems(["Latest", "06Z Tue 15 Sep", "00Z Tue 15 Sep"])
    win.fcst_run.blockSignals(False)
    mb.refresh()
    assert [mb.run_cb.itemText(i) for i in range(mb.run_cb.count())] == \
        ["Latest", "06Z Tue 15 Sep", "00Z Tue 15 Sep"]

    before = win._fcst_anim_spec()[0]["key"]
    mb._pick_run("06Z Tue 15 Sep")
    assert win.fcst_run.currentText() == "06Z Tue 15 Sep", \
        "picking on the page did not pin the cycle on the card"
    spec, _why = win._fcst_anim_spec()
    assert spec["key"] != before, "a pinned cycle is not part of the recipe"
    cmd = spec["command"]
    assert cmd[cmd.index("--run") + 1] == "2026091506"


def test_cycles_are_a_conus_choice_and_say_so_elsewhere(page):
    """forecast_maps owns --run; the OCONUS adapters do not take it, so every
    other region reads the latest run its own feed carries."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    mb.refresh()
    full = mb.run_cb.toolTip()
    assert "posted cycle" in full

    win.fcst_region.setCurrentText("GLOBAL")
    mb.refresh()
    assert not mb.run_cb.isEnabled()
    assert "CONUS-engine choice" in mb.run_cb.toolTip()

    # ...and the real explanation comes back, rather than the row keeping the
    # OCONUS one for ever.
    win.fcst_region.setCurrentText("CONUS")
    mb.refresh()
    assert mb.run_cb.isEnabled()
    assert mb.run_cb.toolTip() == full


def test_the_cycle_list_is_fetched_when_you_open_it_not_on_every_click(page,
                                                                      monkeypatch):
    """Listing cycles is a subprocess and a NOMADS read. Paying for that on
    every model click would be a rota nobody asked for; paying for it on the
    click that is actually asking to SEE the cycles is the whole cost."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    calls = []
    monkeypatch.setattr(win, "on_refresh_runs", lambda: calls.append(1),
                        raising=False)
    mb._runs_for = None
    mb._load_runs()
    assert len(calls) == 1
    mb._load_runs()
    assert len(calls) == 1, "it listed the same model's cycles twice"
    mb._load_runs(force=True)
    assert len(calls) == 2, "⟳ must always go and look again"

    # A different model has a different cycle list.
    mb._pick_model("NAM")
    mb._load_runs()
    assert len(calls) == 3
    mb._pick_model("GFS")
