"""The Mesoanalysis Products view: controls in a column, region map beside.

Same idea as the specialty rail, deliberately not the same width. These rows
are 460–776px wide against a specialty row's ~250, so they get a column sized
to the widest of them rather than the 268px one — a rail that wraps the CONUS
row into a stack has not made anything easier to read.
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

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton  # noqa: E402
from PyQt6.QtCore import Qt                                    # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(app):
    w = G.WeatherLauncherApp()
    # THE ANALYSIS LANE IS STUBBED for the whole module. Every handoff and
    # every pick on the page's Analysis side aims the analysis rota (see
    # _ana_aim), and a real _ana_build spawns a weather_maps render that
    # outlives pytest. It also leaves its QProcess in _ana_proc on this shared
    # window: nothing here pumps events between tests, so _ana_done never
    # runs, and the NEXT handoff only kills the piece in flight and waits for
    # a finished signal instead of building. A test that wants to see the
    # builds monkeypatches its own recorder over this one.
    w._ana_build = lambda spec: None
    yield w
    w.close()


def _products(win):
    sub = win.meso_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index("Products"))
    QApplication.processEvents()
    return sub.currentWidget()


def _toggle(page):
    """The button on the region card. It is named for what pressing it does,
    which depends on what else this half has: "📈 Charts" with the model page
    built (it is the way back to it), Hide map / Show map without one."""
    btns = [b for b in page.findChildren(QPushButton)
            if b.text() in ("Hide map", "Show map", "📈 Charts")]
    assert btns, "no map toggle on the Products view"
    return btns[0]


def test_products_opens_on_the_charts_page_not_the_picker(win):
    """Evan, 2026-09-19: "i want it to appear like this when you click the
    products tab, not that earth selection page. that should only appear when
    you click the button i circled in green."

    So: the sub-tab lands on the Charts page, on its Forecast side, with the
    World Region Picker put away — the picker is what 🗺 (or M) asks for, and
    nothing else brings it up on its own. FIRST in this module on purpose: the
    window is shared, and this is the state it was BUILT in, before any test
    trades the two halves."""
    if getattr(win, "model_browser", None) is None:
        pytest.skip("fb_codmodels not importable in this environment")
    page = _products(win)
    assert win._mb_on_page, "Products opened on the region picker"
    assert _on_screen(win.model_browser, page), "the Charts page is not in front"
    assert not _on_screen(win._region_map_card, page), \
        "the earth selection page is up without anyone asking for it"
    assert win._mb_fcst_btn.isChecked() and not win._mb_ana_btn.isChecked()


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


def _without_the_model_page(win, monkeypatch):
    """The Products view as a host with no fb_codmodels builds it: the region
    map has the right half alone, and Hide map folds that half away for the
    two-up grid. With the model page built the same button swaps the page
    back instead (see test_hide_map_never_blanks_the_model_page_half)."""
    monkeypatch.setattr(win, "model_browser", None, raising=False)


def test_hiding_the_map_restores_the_two_up_grid(win, monkeypatch):
    """The whole tab back, laid out the way it was written for."""
    _without_the_model_page(win, monkeypatch)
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


def test_the_toggle_survives_repetition(win, monkeypatch):
    _without_the_model_page(win, monkeypatch)
    page = _products(win)
    tog = _toggle(page)
    for _ in range(4):
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 2
        tog.click()
        QApplication.processEvents()
        assert win._meso_grid_cols == 1


def _on_screen(w, page):
    """Would `w` be seen with the Products page up? isVisibleTo, not
    isVisible: the offscreen window is never shown, so isVisible is False for
    everything, and what matters is that nothing between the widget and the
    page is hidden."""
    return w.isVisibleTo(page)


def test_hide_map_never_blanks_the_model_page_half(win):
    """The dead end this closes: the region picker in front of the page, and
    its Hide map folded away the whole right half — the model page, the row
    above it and the button itself — beside a rows column the model page
    keeps hidden. The view went blank with nothing on screen to bring it
    back. The old test pressed the hidden Show map from code, so it passed.

    Hide map means the page comes back now — and it is the ONLY button that
    says so since the 🗺/📈 pair went (the picker opens from the chart's own
    🗺 now), so it wears that name and it has to be on screen."""
    if getattr(win, "model_browser", None) is None:
        pytest.skip("fb_codmodels not importable in this environment")
    page = _products(win)
    mb = win.model_browser
    try:
        mb.apply_event({"kind": "map"})            # 🗺 on the chart
        QApplication.processEvents()
        tog = _toggle(page)
        assert _on_screen(tog, page), "the way back is not on the region card"
        assert "Charts" in tog.text(), tog.text()
        assert not _on_screen(mb, page)

        tog.click()
        QApplication.processEvents()
        assert not win._meso_map_host.isHidden(), \
            "Hide map blanked the whole right half"
        assert _on_screen(mb, page), "the model page did not come back"
        assert win._mb_on_page
        assert win._meso_grid_cols == 1, "the rows restacked behind the page"
        # the two sides and ⚙ Rows ride the sub-tab strip (2026-09-28)
        for b in (win._mb_ana_btn, win._mb_fcst_btn, win._mb_rows_btn):
            assert _on_screen(b, win.meso_subtabs), f"{b.text()!r} went off screen"

        # ...and the map is one press away again, its way back and all.
        mb.apply_event({"kind": "map"})
        QApplication.processEvents()
        assert _on_screen(win._region_map_card, page)
        assert _on_screen(_toggle(page), page)
    finally:
        win._show_model_browser(True)
        QApplication.processEvents()


def test_the_mode_row_rides_the_sub_tab_strip_on_products_only(win):
    """2026-09-28: Analysis | Forecast, the Saved look and ⚙ Rows were a band
    of their own over the Charts page, ~38 px of height a chart fit by height
    never got. They stand on the sub-tab strip now, beside Pick a point, and
    only while Products is in front -- every one of them is the page's."""
    if getattr(win, "model_browser", None) is None:
        pytest.skip("fb_codmodels not importable in this environment")
    sub = win.meso_subtabs
    row = win._mb_mode_row
    assert row.parentWidget() is sub.cornerWidget(Qt.Corner.TopRightCorner)
    assert not win._meso_map_host.isAncestorOf(win._mb_ana_btn), \
        "the band over the page is still there"
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    try:
        sub.setCurrentIndex(names.index("Global Analysis"))
        QApplication.processEvents()
        assert not _on_screen(row, sub), "the Charts page's row stood over the globe"
        assert _on_screen(win.locator_btn, sub)
    finally:
        _products(win)
    assert _on_screen(row, sub) and _on_screen(win.locator_btn, sub)


def test_the_region_picker_describes_the_model_page_it_serves(win):
    """With the page built, a region click lands on the page and the rows are
    hidden, so "jump to the matching product row below" and "the region map
    stays where it is" described a layout that is not on screen."""
    if getattr(win, "model_browser", None) is None:
        pytest.skip("fb_codmodels not importable in this environment")
    sub = win.meso_subtabs
    hint = win._region_map_card.findChild(QLabel, "SectionHint")
    words = [hint.text(), win._region_map_toggle.toolTip(),
             sub.tabToolTip(sub.indexOf(win._meso_products_page))]
    for text in words:
        assert "product row" not in text, text
        assert "stays where it is" not in text, text
    assert "Charts page" in words[0] and "Charts page" in words[1]
    assert "Charts page" in words[2] and "⚙ Rows" in words[2]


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
    assert names == ["Global Analysis", "Products"]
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
    sub.setCurrentIndex(names.index("Global Analysis"))          # launched from Browse
    QApplication.processEvents()
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and pw.parentWidget() is win._preview_view
    assert win._tab_name(win.tabs.currentIndex()) == "Preview", \
        "it finished off-screen"
    assert win._sub_tab_name(sub) == "Global Analysis", "the meso sub-tab was moved"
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
    assert len(win.fcst_model_rows) == 23, \
        ("all twenty-three: blend, GFS/NAM/NAM3k/HRRR, RRFS + ensemble, HREF, "
         "SREF, ECMWF, ICON, GDPS, RDPS, UKMET, GEFS, GEPS, 3 AI, ECMWF's two "
         "ensembles, NBM, and the CFS, which joined the row on 2026-09-20 when "
         "it was moved off UCAR's retired collection onto NOMADS; the UKMET, "
         "HREF, SREF and the ECMWF ensembles joined it 2026-09-24")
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
    """forecast_maps.py knows a menu of models. "FrostByte Blend" is a RULE
    for choosing one, and it has to become a real --model in argv or the
    engine hears a name it cannot run. On CONUS the rung is the RRFS since
    2026-09-19 — the HRRR only for what the RRFS has no field for.

    The sector is set here on purpose. The window restores the saved
    pickers, and United States Overview used to make this assertion read
    the overview's old "plain GFS, no tier" answer. The product is named
    for the same reason: a saved Simulated Reflectivity card turns "a normal
    product" into the tier-alone case."""
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_sector.setCurrentText("CONUS")
    assert win._fcst_blend_argv(0, "mslp") == ("gfs", True), "the GFS, with the tier on"
    assert win._fcst_blend_argv(60, "mslp") == ("gfs", True), "the RRFS reaches F060"
    assert win._fcst_blend_argv(0, "simsat") == ("hrrr", False), \
        "no synthetic Tb on the RRFS: the HRRR, whole"
    assert win._fcst_blend_argv(0, "scp") == ("hrrr", False), \
        "no profile stack on the RRFS: the HRRR, whole"
    assert win._fcst_blend_argv(300, "mslp") == ("gfs", False), \
        "past every tier: the base alone, and no --blend to claim otherwise"
    # The overview has no single RRFS file, but the blend is still a
    # composite: the RRFS's four grids over the GFS between them. It used
    # to drop --blend and draw plain GFS under the blend's name.
    win.fcst_sector.setCurrentText("United States Overview")
    assert win._fcst_blend_argv(0, "mslp") == ("gfs", True), "the overview still blends"
    assert win._fcst_blend_argv(0, "simsat") == ("gfs", False), \
        "the HRRR does not cover the overview"
    assert win._fcst_blend_argv(0, "refc") == ("rrfs", False), \
        "simulated radar is the tier alone; the engine draws each RRFS " \
        "grid on the overview and leaves the rest blank"
    win.fcst_sector.setCurrentText("Alaska")
    assert win._fcst_blend_argv(0, "mslp") == ("gfs", True)
    win.fcst_sector.setCurrentText("CONUS")
    # ...and the slider cannot ASK for hour 300 under the blend's name: the
    # blend goes only as far as its shortest model (Evan, 2026-09-19)
    assert win._FCST_MODEL_MAX[win._FCST_BLEND_LABEL] == win._RRFS_BLEND_MAX
    win.fcst_model.setCurrentText(win._FCST_BLEND_LABEL)
    win.fcst_region.setCurrentText("CONUS")
    assert win._fcst_effective_max() == 60
    win.fcst_region.setCurrentText("EU")
    assert win._fcst_effective_max() == 120, "ICON-EU stops at F120"
    win.fcst_region.setCurrentText("ATL")
    assert win._fcst_effective_max() == 180, "ICON global stops at F180"
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_model.setCurrentText("GFS")


def test_the_sector_picker_names_each_box_once(win):
    """One list, not three. The combo used to carry "MW", "SPC: Midwest" and
    "Midwest" as separate rows onto the same --sector key -- eleven places
    offered thirty-three times -- so picking a sector meant reading past two
    copies of every other one. The place name is what is left, and the menu
    no longer spells out whose boxes these are: the tooltip does that."""
    labels = [win.conus_sector.itemText(i)
              for i in range(win.conus_sector.count())]
    assert labels == [win.fcst_sector.itemText(i)
                      for i in range(win.fcst_sector.count())], \
        "the Analysis and Forecast sides offer different sectors"
    assert len(labels) == len(set(labels)), "a label is listed twice"
    assert not [l for l in labels if l.startswith("SPC")], labels
    # Eleven zooms, each named once, plus CONUS and the four OCONUS boxes.
    keys = [k for k in G.WeatherLauncherApp._CONUS_SECTORS.values() if k]
    assert len(keys) == len(set(keys)) == 11, keys
    assert labels[:2] == ["CONUS", "Pacific Northwest"]
    assert "Midwest" in labels and "East Central" in labels


def test_browse_arms_this_page_on_what_it_is_looking_at(win):
    """The handoff behind 🗺 Chart in Products: the region's own ANALYSIS
    row, armed on the product Browse has up."""
    ok, why = win._mapwin_in_products("wind300", "Global", None)
    assert ok, why
    assert win.global_map_type.currentText() == "300 mb Wind Speed"

    # A sector comes over as the ENGINE'S key and lands on SPC's label.
    ok, why = win._mapwin_in_products("vort500", "United States", "mw")
    assert ok, why
    assert win.conus_sector.currentText() == "Midwest"


def test_browse_hands_over_the_box_it_is_on_every_time(win):
    """Midwest, then CONUS: the second handoff left the sector on MW, because
    the whole domain came over as "no sector" and that read as "leave it".
    The status said "CONUS analysis" and Generate drew the Midwest. Hawaii
    armed the CONUS row on whatever box was left there, and
    Australia/Arctic/Antarctica never sent their domain at all.

    Hawaii used to be REFUSED here, because the row was the RAP engine and
    its SPC sectors. Since 2026-09-20 the row draws the four boxes outside
    the CONUS window from the GFS adapter, so the handoff lands like any
    other -- and what this pins is that it lands on the right ENGINE, not
    just the right combo text."""
    ok, why = win._mapwin_in_products("vort500", "United States", "mw")
    assert ok, why
    assert win.conus_sector.currentText() == "Midwest" \
        and "Midwest sector" in why, why

    ok, why = win._mapwin_in_products("vort500", "United States", None)
    assert ok, why
    assert win.conus_sector.currentText() == "CONUS", \
        "a CONUS handoff kept the Midwest box from the one before"
    assert "sector" not in why, why

    win.conus_sector.setCurrentText("Southeast")
    ok, why = win._mapwin_in_products("wind300", "United States", "hawaii")
    assert ok, why
    assert win.conus_sector.currentText() == "Hawaii", why
    assert "Hawaii sector" in why, why
    # ...and Generate on that row runs the GFS adapter at --sector hawaii,
    # not the RAP engine, which has no grid there at all.
    spawned = []
    _was = win._spawn_job
    win._spawn_job = lambda cmd, **k: spawned.append([str(a) for a in cmd])
    try:
        win.on_run_conus()
    finally:
        win._spawn_job = _was
    cmd = spawned[-1]
    assert os.path.basename(cmd[1]) == "us_weather_maps.py", cmd
    assert cmd[cmd.index("--sector") + 1] == "hawaii", cmd
    win.conus_sector.setCurrentText("CONUS")

    cb = win.au_domain
    cb.setCurrentIndex(0)
    assert cb.currentText() != "SY"
    ok, why = win._mapwin_in_products("vort500", "Australia", "SY")
    assert ok, why
    assert cb.currentText() == "SY", "Australia's domain did not travel"
    assert "SY domain" in why, why
    cb.setCurrentIndex(0)

    # The two POLAR regions have no domain left to travel to: their
    # plate-carrée sectors were deleted on 2026-09-20 and the row is the
    # round chart, which covers every one of those boxes. Browse's globe
    # still has the picker (a fetch box on a globe is not a projection), so
    # a sector still arrives — and the handoff lands, saying what it drew.
    for region, key in (("Arctic", "arctic"), ("Antarctica", "antarctica")):
        assert not hasattr(win, "arc_domain") and not hasattr(win, "ant_domain")
        ok, why = win._mapwin_in_products("vort500", region, "GS")
        assert ok, why
        assert "round chart" in why, why
        assert win._ana_is_polar(key)
    # ...and a product the disc engine does not draw is refused in words
    # rather than armed onto a row that would run something else.
    ok, why = win._mapwin_in_products("sbcape", "Arctic", "GS")
    assert not ok and ("does not draw" in why or "no analysis row" in why), why


def test_chart_in_products_sends_the_domain_the_browser_is_on():
    """The browser half: only the US tab passed its second picker."""
    import fb_mapwin
    sent = []

    class _Btn:
        subcommand = "vort500"

    class _Combo:
        def __init__(self, text, index=0):
            self._t, self._i = text, index

        def currentText(self):
            return self._t

        def currentIndex(self):
            return self._i

        def isChecked(self):
            return False

    class _Owner:
        def _mapwin_in_products(self, sub, region, sector=None,
                                boxology=None):
            sent.append((sub, region, sector))
            return True, "armed"

    class _Label:
        def setText(self, _t):
            pass

    class _Panel:
        _owner = _Owner()
        status = _Label()
        boxology = _Combo("")
        _region_now = "Australia"

        def _checked(self):
            return _Btn()

        def _globe_play_stop(self):
            pass

        def _region(self):
            return self._region_now

        def _is_us(self):
            return self._region_now == "United States"

    p = _Panel()
    p.sector = _Combo("SY", 1)
    fb_mapwin.MesoPanel._chart_in_products(p)
    p._region_now, p.sector = "United States", _Combo("Midwest", 7)
    fb_mapwin.MesoPanel._chart_in_products(p)
    p._region_now, p.sector = "Atlantic", _Combo("", -1)
    fb_mapwin.MesoPanel._chart_in_products(p)
    assert sent == [("vort500", "Australia", "SY"),
                    ("vort500", "United States", "mw"),
                    ("vort500", "Atlantic", None)]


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


def test_chart_in_products_puts_the_model_page_on_the_armed_row(win,
                                                                 monkeypatch,
                                                                 tmp_path):
    """300 mb wind over Europe on Browse, 🗺 Chart in Products. The EU row was
    armed and flashed inside the launcher column the model page hides, and
    the status line said "Press Generate" while the only Generate on screen
    was the page's, still on its Forecast side, which runs the forecast card.

    The page comes to Europe's Analysis side, in front of the region map, so
    the Generate you can see runs the row that was armed. No forecast was
    asked for, so the rota is not re-aimed: re-aiming kills a piece in flight
    and starts a render straight away."""
    mb = getattr(win, "model_browser", None)
    if mb is None:
        pytest.skip("fb_codmodels not importable in this environment")
    monkeypatch.setattr(win, "_fan_build", lambda spec: None, raising=False)
    aimed = []
    monkeypatch.setattr(win, "_fan_aim", lambda: aimed.append(1),
                        raising=False)
    # The ANALYSIS rota is what the handoff aims now (2026-09-18: the chart
    # renders in the background and lands on the page, no Generate needed).
    built = []
    monkeypatch.setattr(win, "_ana_build", lambda spec: built.append(spec),
                        raising=False)
    monkeypatch.setattr(win, "_runners", [], raising=False)
    # An idle lane with no cooldowns: a piece in flight turns the handoff into
    # a kill-and-wait (see _ana_aim), which this test never pumps events for.
    monkeypatch.setattr(win, "_ana_proc", None, raising=False)
    monkeypatch.setattr(win, "_ana_fail", {}, raising=False)
    import frostbyte_gui as _g
    monkeypatch.setattr(_g, "PREVIEW_ROOT", str(tmp_path))
    monkeypatch.setattr(_g, "_may_start_lane", lambda *a, **k: True)
    page = _products(win)
    win.fcst_region.setCurrentText("CONUS")
    mb._mode = "Forecast"
    win._show_model_browser(False)          # left on the region map
    try:
        ok, why = win._mapwin_in_products("wind300", "Europe", None)
        assert ok, why
        assert win.eu_map_type.currentText() == "300 mb Wind Speed"
        assert [b["label"] for b in built] == ["300 mb Wind Speed"], \
            "the handoff did not start the armed chart in the analysis lane"
        assert "wind300" in built[0]["command"]

        # The page's own button renders it AGAIN, in the same lane — never
        # the row's Generate, which is a job card and the Preview tab raised.
        runs = []
        monkeypatch.setattr(win, "on_run_fcst", lambda: runs.append("fcst"),
                            raising=False)
        jobs = []
        monkeypatch.setattr(win, "_make_job_card",
                            lambda *a, **k: jobs.append(a), raising=False)
        st = mb.payload()
        mb.apply_event({"kind": "generate", "what": "analysis"})
        assert [b["label"] for b in built] == ["300 mb Wind Speed"] * 2
        assert not runs and not jobs, \
            "the page's Generate started a job instead of the analysis lane"
        assert (st["mode"], st["region"]) == ("Analysis", "Europe")
        assert st["product"] == "300 mb Wind Speed"

        assert mb.isVisibleTo(page) and win._mb_on_page, \
            "the model page is not in front"
        assert not win._meso_products_scroll.isVisibleTo(page), \
            "the rows came back: two product pickers on screen again"
        assert st["status"] == why, "the page does not say what was armed"
        assert not aimed, "an analysis handoff re-aimed the forecast rota"
    finally:
        win.fcst_anim.setChecked(True)
        mb._mode = "Forecast"
        mb._status = ""
        win.fcst_region.setCurrentText("CONUS")
        win._show_model_browser(True)
        QApplication.processEvents()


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
    # The rota's look. A pre-built fan answers only a Generate that would draw
    # the same frames (see on_run_fcst); a Broadcast one renders instead.
    monkeypatch.setattr(win, "_saved_look_pref", "minimal", raising=False)
    # IDLE TIME builds OTHER fans once the one on screen needs nothing: the
    # Blend of the product on screen, the fans looked at lately
    # (_fan_idle_queue). These tests are about the rota's gates for the fan
    # ON SCREEN, so the queue starts empty; the idle fill has tests of its
    # own (test_fan_idle_fill.py, and the Blend twin further down).
    monkeypatch.setattr(win, "_fan_blend_twin", lambda: None, raising=False)
    monkeypatch.setattr(win, "_fan_recent_list", [], raising=False)
    # ...and the keep-warm list, the product on screen on the GFS and the
    # ECMWF too (_fan_note_warm).
    monkeypatch.setattr(win, "_fan_warm_twins", lambda: {}, raising=False)
    monkeypatch.setattr(win, "_fan_warm_list", [], raising=False)
    # A loop on the Satellite or Radar page holds idle time; none here.
    monkeypatch.setattr(GG, "_imagery_in_flight", lambda _o: "")
    win._fan_later = []
    win._fan_parked = {}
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
    """Place the range slider's handles through the slider's own setter —
    the model page's hour-window setting goes through the same door."""
    win.fcst_rng.set_range(0, 384)
    win.fcst_rng.set_handles(a, b)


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

    # ...and Generate serves it instead of spawning. The serve encodes the
    # loop's MP4 off the GUI thread and lands after it (_fan_serve); run that
    # step in line so the landing is here to look at.
    served, spawned = [], []
    win._on_anim_result = lambda *a, **k: served.append(a)
    win._spawn_job = lambda *a, **k: spawned.append(a)
    win._run_ai = lambda fn, on_done: on_done(fn())
    win.on_run_fcst()
    assert served and not spawned, "a whole fan still paid for a render"
    assert served[0][1] == spec["frames"]


def test_idle_time_builds_the_blend_of_the_product_on_screen(fan, tmp_path,
                                                             monkeypatch):
    """Once the fan on screen is whole, idle time builds the FrostByte
    Blend's fan of the same product (Evan, 2026-09-21: the Blend "should be
    priority for any model processed during idled time") -- and under the
    key the page asks for the moment the Blend is picked, or it is a fan
    nothing ever shows. The card is left exactly where it was."""
    win, built = fan
    monkeypatch.delattr(win, "_fan_blend_twin")          # the real one
    blend = win._FCST_BLEND_LABEL
    was = win.fcst_model.currentText()
    assert was != blend
    _build_fan(win, tmp_path, len(win._fcst_anim_spec()[0]["hours"]),
               name="anim_whole_screen")
    _settle(win)
    win._fan_tick()
    assert built, "the fan on screen was whole and idle time did nothing"
    twin = built[0]
    assert twin["model"] == blend
    assert win.fcst_model.currentText() == was, "the card's model moved"
    win.fcst_model.setCurrentText(blend)
    try:
        assert twin["key"] == win._fcst_anim_spec()[0]["key"], \
            "the Blend was built under a key the page never asks for"
    finally:
        win.fcst_model.setCurrentText(was)


def test_the_product_on_screen_is_kept_warm_on_the_gfs_and_ecmwf(
        fan, tmp_path, monkeypatch):
    """The keep-warm list (Evan, 2026-09-27: not every model in idle time,
    the products he reads on the models he compares them on). Each twin is
    read off the card, and has to be the recipe the page asks for the
    moment that model is picked -- a fan under any other key is one nothing
    ever shows. The card is left where it was."""
    win, built = fan
    monkeypatch.delattr(win, "_fan_warm_twins")          # the real one
    blend = win._FCST_BLEND_LABEL
    win.fcst_model.setCurrentText("GFS")
    _build_fan(win, tmp_path, len(win._fcst_anim_spec()[0]["hours"]),
               name="anim_whole_gfs")
    _settle(win)
    win._fan_tick()
    assert win.fcst_model.currentText() == "GFS", "the card's model moved"
    fans = win._fan_warm_list[0]["fans"]
    assert [f["model"] for f in fans] == [blend, "GFS", "ECMWF"]
    assert built and built[0]["model"] == blend, \
        "idle time still builds the Blend first"
    card = {f["model"]: f for f in fans}.pop("GFS")
    assert card["key"] == win._fcst_anim_spec()[0]["key"], \
        "the card's own model is kept as the card's own recipe"
    # A pick moves Step to the model's own cadence (_follow_fcst_step), so
    # coming back to the GFS is not the card this test set up; the twins go
    # last, and only they are held to the hours their pick lands on.
    for f in fans:
        if f is card:
            continue
        win.fcst_model.setCurrentText(f["model"])
        try:
            spec = win._fcst_anim_spec()[0]
            assert f["key"] == spec["key"], \
                f"{f['model']} was kept under a key the page never asks for"
            assert f["hours"] == spec["hours"], \
                f"{f['model']}'s hours are not the ones its pick lands on"
        finally:
            win.fcst_model.setCurrentText("GFS")


def test_saving_a_fan_built_in_pieces_keeps_every_frame(fan, tmp_path,
                                                        monkeypatch):
    """A pre-built fan reaches the product window with the FIRST piece's
    folder as its path and every hour listed beside it — its frames live in
    one anim_* folder per piece. 💾 Save copied that one folder, said "Saved",
    and left the other pieces' frames for the three-day sweep."""
    import fb_paths
    import frostbyte_gui as GG
    win, _built = fan
    # The serve tests above stub these on the window itself; this one needs
    # the real road into the product window, and no real render.
    win.__dict__.pop("_on_anim_result", None)
    spawned = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda *a, **k: spawned.append(a), raising=False)
    # The served loop lands after its MP4 is encoded off the GUI thread.
    monkeypatch.setattr(win, "_run_ai",
                        lambda fn, on_done: on_done(fn()), raising=False)
    out = tmp_path / "output"
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(out))
    flashes = []
    monkeypatch.setattr(win, "_flash_status",
                        lambda msg, *a, **k: flashes.append(msg),
                        raising=False)
    spec, _why = win._fcst_anim_spec()
    hours = spec["hours"]                                  # F000-F024
    first = _piece(tmp_path, "anim_fcst_gfs_mslp_20260917010000", 2)
    second = _piece(tmp_path, "anim_fcst_gfs_mslp_20260917011500", 3)
    for d, hrs in ((first, hours[:2]), (second, hours[2:])):
        win._fan_register(spec["key"], str(d), 8, command=spec["command"],
                          hours=hrs, asked=hrs, run="2026091700")
    src = [(first / "frame_000.png").read_bytes(),
           (first / "frame_001.png").read_bytes()] + \
          [(second / f"frame_{i:03d}.png").read_bytes() for i in range(3)]

    win.on_run_fcst()                                  # served, not rendered
    assert not spawned
    pw = win._product_window()
    i = next(n for n, s in enumerate(pw._slides)
             if s.is_anim and len(s.anim.get("paths") or ()) == len(hours)
             and s.anim["paths"][0].startswith(str(first)))
    pw._goto(i)
    s = pw._slides[i]
    assert s.path == str(first), "the fixture no longer reproduces the fan's shape"
    assert s.path in pw._unkept()

    pw._save_one()
    kept = s.path
    assert os.path.commonpath([kept, str(out)]) == str(out)
    assert sorted(os.listdir(kept)) == [f"frame_{n:03d}.png"
                                        for n in range(len(hours))], \
        "Save kept only the first piece of the fan"
    assert [open(p, "rb").read() for p in s.anim["paths"]] == src, \
        "the kept frames are not the fan's hours, in order"
    assert flashes and "Saved" in flashes[-1]
    assert s.path not in pw._unkept()

    # Now it is in the output tree, Save means a copy wherever you ask —
    # every frame again, not a folder of the first twelve.
    dest = tmp_path / "elsewhere"
    dest.mkdir()
    monkeypatch.setattr(GG.QFileDialog, "getExistingDirectory",
                        staticmethod(lambda *a, **k: str(dest)))
    pw._save_one()
    assert sorted(os.listdir(dest / os.path.basename(kept))) == \
        sorted(os.listdir(kept))

    # Save all keeps a second serving of the same fan whole too, beside the
    # first keep rather than over it.
    win.on_run_fcst()
    j = max(n for n, t in enumerate(pw._slides)
            if t.is_anim and (t.anim.get("paths") or ("",))[0]
            .startswith(str(first)))
    pw._save_all()
    again = pw._slides[j].path
    assert again != kept and os.path.dirname(again) == os.path.dirname(kept)
    assert len(os.listdir(again)) == len(hours)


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
    old = time.time() - win._fan_refresh_s() - 60
    idx[spec["key"]]["built"] = old
    # FRESHNESS IS PER HOUR now (see _fan_register): every hour of this
    # record is from the previous cycle, so every stamp goes back with it.
    idx[spec["key"]]["stamps"] = {h: old for h in idx[spec["key"]]["stamps"]}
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
# And on how that page is built (2026-09-16): make ours mimic it — so the page
# IS a page now, gui_web/model_page.html in a QWebEngineView, and this host
# does two things only: hands the page its state (payload) and lands the
# page's picks on the card (apply_event). The page itself is proved under node
# in test_model_page.py; the view is never made under pytest (a
# QWebEngineProfile built mid-suite SIGABRTs), so the host is tested bare.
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
    # it (see _fan_aim), so without this every pick in this file would spawn
    # a real forecast_maps render that outlives pytest — the hazard this
    # suite has been bitten by before.
    monkeypatch.setattr(win, "_fan_build", lambda spec: None, raising=False)
    _products(win)
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_anim.setChecked(True)
    win.fcst_step.setCurrentText("6")
    _window(win, 0, 48)
    win.model_browser._mode = "Forecast"
    win.model_browser.refresh(now=True)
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
    """A pick on the page is an EVENT; applying it moves the CARD, and the
    next payload reads the card back. A page with its own private model would
    be a page showing hours nothing is pre-building."""
    win, mb = page
    mb.apply_event({"kind": "model", "value": "HRRR"})
    assert win.fcst_model.currentText() == "HRRR"
    assert mb.payload()["model"] == "HRRR"
    mb.apply_event({"kind": "model", "value": "GFS"})

    groups = win._fcst_groups("CONUS")
    cat = "Upper Air"
    label = groups[cat][0]
    mb.apply_event({"kind": "param", "group": cat, "label": label})
    assert win.fcst_map_type.currentText() == label
    assert win.fcst_map_group.currentText() == cat
    st = mb.payload()
    assert (st["group"], st["product"]) == (cat, label)
    assert st["key"].startswith("fan:"), "the page's identity is the fan key"


def test_the_payload_is_the_fan_and_says_what_is_built(page, tmp_path):
    """The lit squares ARE the loading bar COD draws over its image, moved
    somewhere you can read it before you click — the page draws them off
    this, and every URL in it is a frame the page can actually decode."""
    win, mb = page
    st = mb.payload()
    assert st["hours"] == [0, 6, 12, 18, 24, 30, 36, 42, 48]
    assert st["built"] == {} and st["skip"] == []
    assert st["mode"] == "Forecast" and st["region"] == "United States"
    # fb_codmodels.MODEL_GROUPS' order, group by group. The Climate group had
    # been written and stood empty: CFS was filtered out of the page by
    # `name not in known` for as long as the card's own row had no CFS in it,
    # which it gained on 2026-09-20.
    assert [m["name"] for m in st["models"]] == \
        ["HRRR", "RRFS", "RRFS Ensemble", "HREF", "SREF", "NAM 3km", "NAM",
         "RDPS",
         "GFS",
         "ECMWF", "ICON", "GDPS", "UKMET", "GEFS Ensemble", "GEPS Ensemble",
         "ECMWF Ensemble",
         "ECMWF AIFS", "AIGFS", "AIGEFS", "ECMWF AIFS Ensemble",
         "CFS", "NBM", "FrostByte Blend"]
    # The card's own catalog -- less the HREF's and the SREF's groups while
    # they are not the model (2026-09-28: their charts are theirs alone, and
    # their buttons are how in; fb_codmodels.ENS_OWN).
    import fb_codmodels                                          # noqa: PLC0415
    model = win.fcst_model.currentText()
    assert [c["group"] for c in st["catalog"]] == [
        g for g in win._fcst_groups("CONUS")
        if g not in fb_codmodels.ENS_OWN or g == model]
    assert st["window"] == [0, 48] and st["step"] == "6"
    assert [s["label"] for s in st["sectors"]][:2] == \
        ["CONUS", "Pacific Northwest"]

    _build_fan(win, tmp_path, 6)
    st = mb.payload()
    assert sorted(int(h) for h in st["built"]) == [0, 6, 12, 18, 24, 30]
    assert all(u.startswith("file://") and u.endswith(".png") for u in st["built"].values()), \
        "with no proxy made yet the page draws the PNG itself"
    assert mb._hour == 0, "the host follows the first built hour until the page says otherwise"


def test_the_hour_the_page_reports_is_bookkeeping_not_a_pick(page, tmp_path):
    win, mb = page
    _build_fan(win, tmp_path, 6)
    mb.refresh(now=True)
    mb.apply_event({"kind": "hour", "value": 18})
    assert mb._hour == 18
    mb.apply_event({"kind": "hour", "value": 42})      # not built: ignored
    assert mb._hour == 18
    mb.apply_event({"kind": "hour", "value": "x"})
    assert mb._hour == 18


def test_changing_the_product_changes_the_fan_under_the_page(page, tmp_path):
    """The recipe follows the pickers, so a different parameter is a different
    fan — and its hours are unbuilt until that one is built too."""
    win, mb = page
    _build_fan(win, tmp_path, 6)
    assert mb.payload()["built"], "the built fan did not reach the page"
    groups = win._fcst_groups("CONUS")
    other = next(l for l in groups["Upper Air"]
                 if l != win.fcst_map_type.currentText())
    mb.apply_event({"kind": "param", "group": "Upper Air", "label": other})
    assert not mb.payload()["built"], "a different product served the old product's fan"


def test_build_goes_through_the_rotas_own_lane(page, monkeypatch):
    """Not a second way to render. The same lane, so pressing it while the
    background is working is a sentence rather than a duplicate build."""
    import fb_limits
    win, mb = page
    started = []
    monkeypatch.setattr(win, "_fan_build", lambda spec: started.append(spec),
                        raising=False)
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    win._fan_proc = None
    win._runners = set()
    mb.apply_event({"kind": "build"})
    assert started and "--animate" in started[0]["command"]
    assert started[0]["hours"] == win._fcst_anim_spec()[0]["hours"], \
        "a nine-hour window is one piece; the rota's chunker decides that"
    assert "building" in mb.payload()["status"]

    # Pressing it while the SAME product is building is a sentence, not a
    # duplicate render.
    started.clear()
    win._fan_proc = object()
    win._fan_spec = {"key": win._fcst_anim_spec()[0]["key"], "label": "x",
                     "hours": [0, 6]}
    mb.apply_event({"kind": "build"})
    assert not started, "it started a second build beside the rota's"
    st = mb.payload()
    assert "already building" in st["status"]
    assert st["building"], "the page is not told the rota is on this fan"

    # Pressing it while some OTHER product is building takes the lane: asking
    # for this one is asking for this one.
    started.clear()
    win._fan_proc = object()
    win._fan_spec = {"key": "some other product", "label": "other"}
    mb.apply_event({"kind": "build"})
    assert started, "the press was refused on behalf of a chart not on screen"
    win._fan_proc = None
    win._fan_spec = None


def test_the_two_halves_trade_places_without_a_third_sub_tab(page):
    win, mb = page
    win._show_model_browser(False)
    assert not mb.isVisible() or not win._mb_on_page
    win._show_model_browser(True)
    assert win._mb_on_page
    # ...and the page's own map icon is the same swap.
    mb.apply_event({"kind": "map"})
    assert not win._mb_on_page
    win._show_model_browser(True)


def test_the_row_above_the_page_is_the_two_sides_and_follows_a_handoff(page):
    """Evan, 2026-09-19: the region picker moved onto the chart, so the
    button beside Charts is "redundant... maybe Analysis and Forecast can be
    brought up to where the region map and charts tabs are now." They are —
    and being Qt buttons now, they have to follow the side when it moves
    without them, which it does on every Browse handoff."""
    win, mb = page
    try:
        win._pick_model_mode("Analysis")
        assert mb._mode == "Analysis"
        assert win._mb_ana_btn.isChecked() and not win._mb_fcst_btn.isChecked()
        assert win._mb_on_page, "a side is the page's; the map cannot show one"

        win._pick_model_mode("Forecast")
        assert mb._mode == "Forecast" and win._mb_fcst_btn.isChecked()

        # Moved from underneath (the page's own picks, and Browse's handoff):
        # the row is lit by the refresh every one of those ends in.
        mb.apply_event({"kind": "mode", "value": "Analysis"})
        mb.refresh(now=True)
        assert win._mb_ana_btn.isChecked() and not win._mb_fcst_btn.isChecked()
    finally:
        mb._mode = "Forecast"
        mb.refresh(now=True)
        win._show_model_browser(True)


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
    mb.apply_event({"kind": "param", "group": "Upper Air", "label": label})
    assert win.fcst_map_type.currentText() == label


def test_the_page_sets_no_floor_for_the_window(page):
    """The regression that cost the window its maximize button: the panel's
    bars did not wrap, so the WINDOW's minimum width went to 1976 on a 1920
    screen and the window manager dropped the button. A web page asks for
    nothing; the host must not either."""
    win, mb = page
    assert mb.minimumWidth() == 0
    assert mb.minimumSizeHint().width() < 300, \
        f"the model page wants {mb.minimumSizeHint().width()}px of minimum"
    assert mb.stage.minimumSizeHint().width() < 300, \
        "the stage's message is demanding width again — wordWrap it"


def test_the_mode_switch_changes_the_catalogue_and_the_handler(page):
    win, mb = page
    mb.apply_event({"kind": "mode", "value": "Analysis"})
    assert mb._mode == "Analysis"
    st = mb.payload()
    assert st["mode"] == "Analysis" and st["hours"] == [] and st["built"] == {}
    assert st["key"].startswith("Analysis:United States:")
    # The handlers are wrapped for the recents ledger, so identity is the
    # honest check, not __name__.
    g, t, run = mb._row()
    assert run is not None
    assert t is win.conus_map_type and g is win.conus_map_group, \
        "Analysis did not stand on the region's own launcher row"
    assert [c["group"] for c in st["catalog"]] == list(win._meso_row_groups["conus"])
    mb.apply_event({"kind": "mode", "value": "Forecast"})
    g, t, run = mb._row()
    assert t is win.fcst_map_type and g is win.fcst_map_group
    assert mb.payload()["hours"]


def test_the_region_pick_moves_the_card_and_the_catalogue(page):
    win, mb = page
    mb.apply_event({"kind": "region", "value": "Europe"})
    assert win.fcst_region.currentText() == "EU"
    st = mb.payload()
    assert st["region"] == "Europe"
    assert st["sectors"] == [], "SPC sectors are CONUS's alone"
    # The row is no longer all-or-nothing out here. Since 2026-09-21 the
    # global models draw every world region (forecast_maps over the region's
    # box; GFS and the blend on the region's own adapter), so what is live is
    # the global set and nothing else -- the CONUS-gridded models stay dim.
    live = {m["name"] for m in st["models"] if not m.get("off")}
    assert live <= set(G.WORLD_FCST_MODELS), live
    assert {"GFS", win._FCST_BLEND_LABEL, "ECMWF"} <= live, live
    dim = {m["name"] for m in st["models"] if m.get("off")}
    assert {"HRRR", "NAM 3km", "NAM", "RRFS"} <= dim, dim
    assert [c["group"] for c in st["catalog"]] == list(win._fcst_groups("EU"))
    mb.apply_event({"kind": "region", "value": "Atlantis"})     # unknown: ignored
    assert win.fcst_region.currentText() == "EU"
    mb.apply_event({"kind": "region", "value": "United States"})
    assert win.fcst_region.currentText() == "CONUS"
    # ...and a region the card was restored to is what the page shows, even
    # when nobody picked it on the page.
    win.fcst_region.setCurrentText("EU")
    assert mb.payload()["region"] == "Europe"
    win.fcst_region.setCurrentText("CONUS")


def test_a_polar_box_on_the_region_map_is_the_round_chart(page):
    """Evan, 2026-09-16: ANTARCTICA on the region map drew the Peninsula
    sector. The box is the disc — domain, catalog and engine — and since
    2026-09-20 there is no way back to a sector: the plate-carrée cuts were
    deleted at both poles, so the region has no second picker at all."""
    win, mb = page
    win._show_model_browser(False)                    # the map in front
    win._on_region_picked("antarctica")
    assert win.fcst_region.currentText() == "ANTARCTICA"
    assert not hasattr(win, "fcst_ant_domain")
    items = [win.fcst_map_type.itemText(i)
             for i in range(win.fcst_map_type.count())]
    assert set(items) <= set(win._FCST_POLAR_CMD), items
    spec, why = win._fcst_anim_spec()
    assert spec is not None, why
    assert os.path.basename(spec["command"][1]) == "antarctica_polar.py"
    assert "--domain" not in spec["command"]
    st = mb.payload()
    assert st["sectors"] == [] and st["sector"] == "", st
    # ...and the ANALYSIS row for the same region is the same disc engine.
    assert win._ana_is_polar("antarctica")
    assert set(win._analysis_row_groups("antarctica")) == {"Surface",
                                                           "Upper Air"}
    mb.apply_event({"kind": "region", "value": "United States"})
    win._show_model_browser(True)


def test_a_sector_step_and_window_land_on_the_card(page):
    win, mb = page
    mb.apply_event({"kind": "sector", "value": "Midwest"})
    assert win.fcst_sector.currentText() == "Midwest"
    assert mb.payload()["sector"] == "Midwest"
    mb.apply_event({"kind": "step", "value": "3"})
    assert win.fcst_step.currentText() == "3"
    mb.apply_event({"kind": "step", "value": "7"})                # not a rung
    assert win.fcst_step.currentText() == "3"
    mb.apply_event({"kind": "window", "lo": 6, "hi": 96})
    assert win.fcst_rng.get() == (6, 96)
    st = mb.payload()
    assert st["window"] == [6, 96] and st["hours"][0] == 6 and st["hours"][-1] == 96
    mb.apply_event({"kind": "window", "lo": "x", "hi": 96})        # junk: ignored
    assert win.fcst_rng.get() == (6, 96)
    mb.apply_event({"kind": "sector", "value": "CONUS"})
    mb.apply_event({"kind": "step", "value": "6"})
    mb.apply_event({"kind": "window", "lo": 0, "hi": 48})


def test_the_range_slider_setter_snaps_clamps_and_tells_the_card(win):
    """RangeSlider had one callback attribute and the card owned it; the page
    handing it a window has to fire the same hint the card's own drag does."""
    rng = win.fcst_rng
    rng.set_range(0, 384, 6)
    seen = []
    old = rng.changed
    rng.changed = lambda: seen.append(rng.get())
    try:
        rng.set_handles(7, 500)
        assert rng.get() == (6, 384)
        rng.set_handles(30, 12)
        assert rng.get() == (30, 36), \
            "a window is a RANGE: the upper handle keeps a step ahead"
        rng.set_handles(384, 384)
        assert rng.get() == (378, 384), "at the cap the lower handle yields"
        assert len(seen) == 3
    finally:
        rng.changed = old
        rng.set_handles(0, 48)


def test_a_full_run_window_follows_the_model_to_a_longer_one(win):
    """Evan, 2026-09-23: browse RRFS, pick the GFS, and the window still
    stopped at F060 until 384 was typed. A handle on the cap means the whole
    run and rides it; any other hour is kept, up to the new cap."""
    win.fcst_region.setCurrentText("CONUS")
    model, rng = win.fcst_model.currentText(), win.fcst_rng
    try:
        rng.set_range(0, 384, 6)
        rng.set_handles(0, 384)
        win.fcst_model.setCurrentText("RRFS")
        assert rng.get() == (0, 60)
        win.fcst_model.setCurrentText("GFS")
        assert rng.get() == (0, 384), "the window stayed at the short model's end"
        rng.set_handles(0, 48)
        win.fcst_model.setCurrentText("HRRR")          # Latest: F018
        assert rng.get() == (0, 18)
        win.fcst_model.setCurrentText("GFS")
        assert rng.get() == (0, 48), "a picked hour is not the end of the run"
    finally:
        win.fcst_model.setCurrentText(model)
        rng.set_handles(0, 48)


def test_saving_an_hour_keeps_the_full_frame(page, tmp_path, monkeypatch):
    """💾 on the page keeps the hour on screen — the PNG the engine wrote,
    never the proxy the page draws."""
    win, mb = page
    _build_fan(win, tmp_path, 6)
    mb.refresh(now=True)
    kept = []
    monkeypatch.setattr(win, "_keep_anim_frame",
                        lambda path, label="": kept.append((path, label)) or "/out/x.png",
                        raising=False)
    mb.apply_event({"kind": "save", "hour": 12})
    assert kept and kept[0][0].endswith("frame_002.png") and kept[0][1] == "F012"
    assert "Saved F012" in mb.payload()["status"]
    mb.apply_event({"kind": "save", "hour": 42})       # not built
    assert "Nothing" in mb.payload()["status"]


def test_the_card_tells_the_page_when_its_pickers_move(page):
    """Every picker the page mirrors — and the range slider, which has no
    signal and whose one callback the card already owned — repaints the page
    when it moves, or a drag on the card's handles left the grid stale."""
    win, mb = page
    seen = []
    orig = mb.refresh
    mb.refresh = lambda: seen.append(1) or orig()
    try:
        win.fcst_run.setCurrentText("Latest")
        n0 = len(seen)
        win.fcst_rng.set_handles(0, 30)
        assert len(seen) > n0, "a moved hour window did not reach the page"
        assert win.fcst_rng.get() == (0, 30)
        n1 = len(seen)
        was = win.fcst_map_group.currentText()
        other = next(g for g in win._fcst_groups("CONUS") if g != was)
        win.fcst_map_group.setCurrentText(other)
        assert len(seen) > n1, "a group change did not reach the page"
    finally:
        mb.refresh = orig
        win.fcst_rng.set_handles(0, 48)
        win.fcst_map_group.setCurrentText("Surface")


def test_the_analysis_rows_tell_the_page_when_they_move(page):
    """On its Analysis side the page names the region row's own product, and
    that row also moves behind ⚙ Rows and under Browse's handoff. A move the
    page could not see left it naming the product before."""
    win, mb = page
    seen = []
    orig = mb.refresh
    mb.refresh = lambda *a, **k: seen.append(1) or orig(*a, **k)
    was = win.eu_map_type.currentText()
    try:
        other = next(win.eu_map_type.itemText(i)
                     for i in range(win.eu_map_type.count())
                     if win.eu_map_type.itemText(i) != was)
        win.eu_map_type.setCurrentText(other)
        assert seen, "a product change on an analysis row did not reach the page"
    finally:
        mb.refresh = orig
        win.eu_map_type.setCurrentText(was)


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
    mb.apply_event({"kind": "param", "group": "Upper Air", "label": first})
    assert started, "picking a product did not aim the rota at it"
    assert first in started[-1]["label"]
    left = win._fan_proc

    second = "Surface Forecast (MSLP)"
    mb.apply_event({"kind": "param", "group": "Surface", "label": second})
    assert left.killed, "the old product kept the lane after you moved on"
    win._fan_done(started[-1], 9)          # what the kill fires
    assert second in started[-1]["label"], \
        "the rota did not follow the selection"
    # ...and a dropped piece is not booked as a failure: nothing misbehaved.
    assert not win._fan_fail.get(started[0]["key"]), \
        "changing your mind cooled down a product that never failed"


def test_no_browser_process_is_made_under_pytest(page):
    """A QWebEngineProfile built partway through a pytest session SIGABRTs
    rather than raising, so the host must never make its view here — the
    page is proved under node instead (test_model_page.py)."""
    win, mb = page
    assert mb.web is None
    assert mb._ensure_web() is None
    assert not mb.stage.isHidden()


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


def test_the_first_piece_is_short_and_the_ones_after_it_are_not(fan, tmp_path):
    """A piece costs about 5.6 s that is not a frame — a new interpreter, the
    engine's imports, the catalog, frame 0 alone in the parent — against
    ~15 s for a GFS twelve. Six of those in a 65-hour fan is a fifth of the fan
    spent starting up, so only the FIRST piece is twelve hours: that is the
    one being waited for, on a grid with nothing in it yet. The rest are
    FAN_CHUNK_LATER, and the frames inside a piece still land one at a time
    (ANIM_FRAME), so a longer piece is not a longer dark spell."""
    win, built = fan
    try:
        win.fcst_region.setCurrentText("CONUS")
        win.fcst_step.setCurrentText("1")
        _window(win, 0, 120)
        spec, why = win._fcst_anim_spec()
        assert spec is not None, why
        first = win._fan_next_piece(spec)
        assert first["hours"] == list(range(0, _G.FAN_CHUNK))
        # ...and the hint names the window the NEXT run will really ask for,
        # or the engine prefetches half of it.
        assert first["next_fhr"] == (
            f"{_G.FAN_CHUNK}-{_G.FAN_CHUNK + _G.FAN_CHUNK_LATER - 1}/1")

        d = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_chunk"
        d.mkdir(parents=True)
        from PyQt6.QtGui import QImage
        for i in range(len(first["hours"])):
            img = QImage(8, 6, QImage.Format.Format_RGB32)
            img.fill(0x101010)
            assert img.save(str(d / f"frame_{i:03d}.png"))
        win._fan_register(first["key"], str(d), 8, command=first["command"],
                          hours=first["hours"], asked=first["hours"])

        nxt = win._fan_next_piece(spec)
        assert _G.FAN_CHUNK_LATER > _G.FAN_CHUNK
        assert nxt["hours"] == list(
            range(_G.FAN_CHUNK, _G.FAN_CHUNK + _G.FAN_CHUNK_LATER)), \
            "a piece after the first is still paying the startup every " \
            "twelve hours"
    finally:
        win.fcst_step.setCurrentText("6")
        _window(win, 0, 24)


def test_a_blend_fan_is_built_in_pieces_of_the_model_the_fan_names(fan,
                                                                   tmp_path):
    """The Blend is resolved against a window's far end, and a piece used to
    be resolved against ITS OWN far end: F000-F011 of a 0-120 Blend fan came
    out --model hrrr while the fan said --model gfs. The piece filed under a
    key nobody looked up, so the next tick found nothing and rendered the same
    twelve hours again, for ever — and the page never said "building…",
    because the busy key was not the page's."""
    win, built = fan
    try:
        win.fcst_region.setCurrentText("CONUS")
        win.fcst_model.setCurrentText("FrostByte Blend")
        win.fcst_step.setCurrentText("1")
        _window(win, 0, 120)
        spec, why = win._fcst_anim_spec()
        assert spec is not None, why
        cmd = spec["command"]
        assert cmd[cmd.index("--model") + 1] == "gfs", "past F048 the blend is GFS"

        piece = win._fan_next_piece(spec)
        assert piece["hours"] == list(range(0, _G.FAN_CHUNK))
        assert piece["key"] == spec["key"], \
            "a piece of the fan filed under a different recipe than the fan"
        pcmd = piece["command"]
        assert pcmd[pcmd.index("--model") + 1] == "gfs"

        # ...and once that piece has landed, the rota moves on to the next.
        d = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_blend"
        d.mkdir(parents=True)
        from PyQt6.QtGui import QImage
        for i in range(len(piece["hours"])):
            img = QImage(8, 6, QImage.Format.Format_RGB32)
            img.fill(0x101010)
            assert img.save(str(d / f"frame_{i:03d}.png"))
        win._fan_register(piece["key"], str(d), 8, command=piece["command"],
                          hours=piece["hours"], asked=piece["hours"])
        nxt = win._fan_next_piece(spec)
        assert nxt["hours"][0] == _G.FAN_CHUNK, \
            "the rota went back for the piece that had just landed"
        _settle(win)
        win._fan_tick()
        assert built and built[-1]["key"] == spec["key"]
    finally:
        win.fcst_model.setCurrentText("GFS")
        win.fcst_step.setCurrentText("6")
        _window(win, 0, 24)



# ---------------------------------------------------------------------------
# Picking a model RUN
# ---------------------------------------------------------------------------
def test_the_run_picker_pins_a_cycle_and_changes_the_recipe(page):
    """Evan, 2026-09-16: "I'd like to be able to select different model runs
    like I can in other parts of the app."

    The card has had this control behind a ⟳ for a long time; the page lists
    the cycles COD's way and a pick pins one on the card — one run state, not
    two — and a pinned cycle is part of the recipe, so the rota builds THAT
    cycle's hours rather than going on filling the last one."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    assert mb.payload()["runs"]["enabled"]

    # The launcher fills its combo off the UI thread; stand in for the landing.
    win._fcst_run_stamps = {"06Z Tue 15 Sep": "2026091506",
                            "00Z Tue 15 Sep": "2026091500"}
    win.fcst_run.blockSignals(True)
    win.fcst_run.clear()
    win.fcst_run.addItems(["Latest", "06Z Tue 15 Sep", "00Z Tue 15 Sep"])
    win.fcst_run.blockSignals(False)
    assert mb.payload()["runs"]["items"] == [
        {"label": "Latest", "stamp": ""},
        {"label": "06Z Tue 15 Sep", "stamp": "2026091506"},
        {"label": "00Z Tue 15 Sep", "stamp": "2026091500"}], \
        "the page draws COD's per-date table off each cycle's stamp"

    before = win._fcst_anim_spec()[0]["key"]
    mb.apply_event({"kind": "run", "value": "06Z Tue 15 Sep"})
    assert win.fcst_run.currentText() == "06Z Tue 15 Sep", \
        "picking on the page did not pin the cycle on the card"
    spec, _why = win._fcst_anim_spec()
    assert spec["key"] != before, "a pinned cycle is not part of the recipe"
    cmd = spec["command"]
    assert cmd[cmd.index("--run") + 1] == "2026091506"
    st = mb.payload()
    assert st["run_stamp"] == "2026091506"
    win.fcst_run.setCurrentText("Latest")


def test_cycles_are_a_conus_choice_and_say_so_elsewhere(page):
    """forecast_maps owns --run; the OCONUS adapters do not take it, so every
    other region reads the latest run its own feed carries."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    full = mb.payload()["runs"]
    assert full["enabled"] and "posted cycle" in full["tip"]

    win.fcst_region.setCurrentText("GLOBAL")
    off = mb.payload()["runs"]
    assert not off["enabled"] and "CONUS-engine choice" in off["tip"]

    # ...and the real explanation comes back, rather than the row keeping the
    # OCONUS one for ever.
    win.fcst_region.setCurrentText("CONUS")
    assert mb.payload()["runs"]["tip"] == full["tip"]


def test_the_cycle_list_is_fetched_when_you_open_it_not_on_every_click(page,
                                                                      monkeypatch):
    """Listing cycles is a subprocess and a NOMADS read. Paying for that on
    every model click would be a rota nobody asked for; paying for it on the
    click that is actually asking to SEE the cycles — the page's Select Run
    accordion opening — is the whole cost."""
    win, mb = page
    win.fcst_region.setCurrentText("CONUS")
    calls = []
    monkeypatch.setattr(win, "on_refresh_runs",
                        lambda select_newest=True: calls.append(select_newest),
                        raising=False)
    mb._runs_for = None
    mb.apply_event({"kind": "runs_open"})
    assert calls == [False], \
        "listing the cycles must not PIN the newest — that changes the recipe under the fan"
    mb.apply_event({"kind": "runs_open"})
    assert len(calls) == 1, "it listed the same model's cycles twice"
    mb.apply_event({"kind": "runs_open", "force": True})
    assert len(calls) == 2, "⟳ must always go and look again"

    # A different model has a different cycle list.
    mb.apply_event({"kind": "model", "value": "NAM"})
    mb.apply_event({"kind": "runs_open"})
    assert len(calls) == 3
    mb.apply_event({"kind": "model", "value": "GFS"})
    # ...and the card empties its list on a region change, so a round trip
    # through another region lists this model's cycles again.
    mb.apply_event({"kind": "region", "value": "Europe"})
    mb.apply_event({"kind": "region", "value": "United States"})
    mb.apply_event({"kind": "runs_open"})
    assert len(calls) == 4, "after a region round-trip the cycle list was stale"


def test_build_asks_for_the_next_piece_never_the_whole_window(page, tmp_path,
                                                             monkeypatch):
    """The first cut handed _fan_build the whole recipe — at a 1-hour step a
    385-chart job landing hours later all at once, the dark-grid failure the
    pieces exist to end. ↻ Build goes through the rota's own chunker: the
    hours still missing, FAN_CHUNK at a time, oldest first — and a whole fan
    is a sentence, not a render."""
    import fb_limits
    win, mb = page
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    started = []
    monkeypatch.setattr(win, "_fan_build", lambda spec: started.append(spec),
                        raising=False)
    win._fan_proc = None
    win._runners = set()
    _build_fan(win, tmp_path, 3)                 # F000, F006, F012 are on disk
    mb.refresh(now=True)
    mb.apply_event({"kind": "build"})
    assert started, "nothing was asked for"
    spec = win._fcst_anim_spec()[0]
    assert started[0]["hours"] == spec["hours"][3:], \
        "it asked for hours already built, or not for the rest"
    started.clear()
    _build_fan(win, tmp_path, len(spec["hours"]))
    mb.refresh(now=True)
    mb.apply_event({"kind": "build"})
    assert not started and "Every hour" in mb.payload()["status"]


def test_build_keeps_the_rotas_gates(page, monkeypatch):
    """Over the cap and your own run in flight: the refusals _fan_tick keeps
    for a click, said on the page instead of in silence. A full lane budget
    is NOT one of them -- a press is a person, and 'every lane is busy, try
    again shortly' is true for minutes after every launch."""
    import fb_limits
    win, mb = page
    started = []
    monkeypatch.setattr(win, "_fan_build", lambda spec: started.append(spec),
                        raising=False)
    monkeypatch.setattr(fb_limits, "may_start_lane", lambda: True)
    win._fan_proc = None
    win._runners = set()
    try:
        win.fcst_step.setCurrentText("1")
        _window(win, 0, 384)
        assert win._fcst_anim_spec()[0]["frames"] > _G.FAN_MAX_FRAMES
        mb.apply_event({"kind": "build"})
        st = mb.payload()
        assert not started and "over the" in st["status"]
        assert st["rota"] == "over_cap" and "narrow" in st["rota_hint"].lower()
        win.fcst_step.setCurrentText("6")
        _window(win, 0, 48)
        win._runners = {object()}
        mb.apply_event({"kind": "build"})
        assert not started and "own run" in mb.payload()["status"]
        win._runners = set()
        monkeypatch.setattr(fb_limits, "may_start_lane", lambda: False)
        monkeypatch.setattr(_G, "_may_start_lane", lambda *a, **k: False)
        mb.apply_event({"kind": "build"})
        assert started, "↻ Build was refused by the background budget"
        assert "busy" not in mb.payload()["status"]
    finally:
        win.fcst_step.setCurrentText("6")
        _window(win, 0, 48)
        win._runners = set()


def test_generate_says_what_it_makes(page, monkeypatch):
    """The card's hidden Output radio used to decide still-or-loop behind
    the page's back. The page's two buttons set it."""
    win, mb = page
    runs = []
    monkeypatch.setattr(win, "on_run_fcst", lambda: runs.append(1), raising=False)
    mb.apply_event({"kind": "generate", "what": "still", "hour": 12})
    assert runs == [1]
    assert win.fcst_still.isChecked() and win.fcst_fhr.text() == "12"
    assert mb.payload()["output"] == {"mode": "still", "fhr": "12"}
    mb.apply_event({"kind": "generate", "what": "fan"})
    assert runs == [1, 1] and win.fcst_anim.isChecked()
    assert mb.payload()["output"]["mode"] == "fan"


def test_the_analysis_side_offers_the_sector_its_row_draws(page, monkeypatch):
    """Evan, 2026-09-18, over a Southeast surface analysis with Region on
    "United States": the row's sector combo (restored, out of sight) drew
    the chart and the page had no picker for it on the Analysis side."""
    win, mb = page
    built = []
    monkeypatch.setattr(win, "_ana_build", lambda spec: built.append(spec),
                        raising=False)
    # Earlier tests leave a recorder over _spawn_job on this shared window;
    # the row's command is read through the real one (see _ana_command).
    monkeypatch.setattr(win, "_spawn_job",
                        G.WeatherLauncherApp._spawn_job.__get__(win),
                        raising=False)
    was = win.conus_sector.currentText()
    try:
        win.conus_sector.setCurrentText("Southeast")
        mb.apply_event({"kind": "mode", "value": "Analysis"})
        st = mb.payload()
        assert st["sector_label"] == "Sector" and st["sector"] == "Southeast"
        # The whole list the row offers -- the CONUS domain and the eleven
        # zooms, then the four United States boxes outside that window.
        assert ([s["label"] for s in st["sectors"]]
                == win._conus_sector_items())
        assert [s["label"] for s in st["sectors"]][-4:] == [
            "Alaska", "Hawaii", "Puerto Rico & Caribbean",
            "United States Overview"]
        assert "--sector" in win._ana_command("conus")
        mb.apply_event({"kind": "sector", "value": "CONUS"})
        assert win.conus_sector.currentText() == "CONUS"
        assert "--sector" not in win._ana_command("conus"), \
            "United States, whole, is what the rota is asked for"
        assert built and "--sector" not in built[-1]["command"]
    finally:
        win.conus_sector.setCurrentText(was)
        mb._mode = "Forecast"


def test_fronts_the_prebuild_switch_and_a_domain_region_reach_the_card(page):
    win, mb = page
    win.fcst_map_type.setCurrentText("Surface Forecast (MSLP)")
    st = mb.payload()
    assert st["fronts"]["enabled"], "fronts ride the CONUS surface chart"
    mb.apply_event({"kind": "fronts", "value": True})
    assert win.fcst_fronts.isChecked() and mb.payload()["fronts"]["on"]
    mb.apply_event({"kind": "fronts", "value": False})
    assert not win.fcst_fronts.isChecked()
    was = win.fan_prebuild.isChecked()
    try:
        mb.apply_event({"kind": "fan", "value": not was})
        assert win.fan_prebuild.isChecked() == (not was)
        assert mb.payload()["fan_enabled"] == (not was)
    finally:
        win.fan_prebuild.setChecked(was)
    # A region with domains offers them where CONUS offers SPC sectors.
    mb.apply_event({"kind": "region", "value": "Australia"})
    st = mb.payload()
    assert st["sector_label"] == "Domain"
    assert [s["label"] for s in st["sectors"]] == \
        [win.fcst_au_domain.itemText(i) for i in range(win.fcst_au_domain.count())]
    mb.apply_event({"kind": "sector", "value": st["sectors"][-1]["label"]})
    assert win.fcst_au_domain.currentText() == st["sectors"][-1]["label"]
    mb.apply_event({"kind": "region", "value": "United States"})
    assert mb.payload()["sector_label"] == "Sector"


def test_freshness_is_judged_hour_by_hour(fan, tmp_path):
    """One `built` stamp on the record re-stamped itself on every merged
    piece — so once a 'Latest' fan aged past its cycle, the rota rebuilt
    F000-F033, the merge kept the OLD cycle's F036-F384 beside them, and the
    whole thing was served as one fresh run until the three-day sweep. Each
    hour keeps its own stamp now; the stale ones leave and the lookup says
    how old each survivor is."""
    import json as _json
    import time
    win, _built = fan
    spec = _build_fan(win, tmp_path, 2, name="anim_a")          # F000, F006
    hours = spec["hours"]                                        # five of them
    idx = win._fan_index()
    old = time.time() - win._fan_refresh_s() - 60
    idx[spec["key"]]["stamps"] = {h: old for h in idx[spec["key"]]["stamps"]}
    with open(win._fan_index_path(), "w", encoding="utf-8") as f:
        _json.dump(idx, f)
    # a fresh piece lands beside the stale ones
    d = tmp_path / "preview" / "forecast_maps" / "20260915" / "anim_b"
    d.mkdir(parents=True, exist_ok=True)
    from PyQt6.QtGui import QImage
    for i in range(2):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x202020)
        assert img.save(str(d / f"frame_{i:03d}.png"))
    piece = win._fcst_anim_spec(a=hours[2], b=hours[3])[0]      # F012, F018
    win._fan_register(spec["key"], str(d), 8, command=piece["command"])
    warm = win._fan_lookup(spec["key"])
    assert sorted(warm["hours"]) == hours[2:4], \
        "the previous cycle's hours were served beside the new piece"
    assert all(a < 120 for a in warm["ages"].values())
    assert warm["age"] == min(warm["ages"].values())
    nxt = win._fan_next_piece(spec)
    assert nxt["hours"][0] == hours[0], "the stale hours must be asked for again"


def test_a_landing_frame_lights_its_square_before_the_piece_is_done(fan, tmp_path):
    """COD's grid fills as their server finishes each hour. The fan lane now
    announces each frame it has placed (ANIM_FRAME, with its proxy already
    written) and the rota files it at once — so the page lights that square
    while the rest of the piece is still rendering, instead of the whole
    piece appearing minutes later."""
    win, _built = fan
    spec, _why = win._fcst_anim_spec()
    d = tmp_path / "preview" / "forecast_maps" / "20260916" / "anim_live"
    d.mkdir(parents=True)
    from PyQt6.QtGui import QImage
    img = QImage(8, 6, QImage.Format.Format_RGB32)
    img.fill(0x303030)
    png = d / "frame_001.png"
    assert img.save(str(png))
    h = spec["hours"][1]

    class _Proc:
        def __init__(self, data):
            self.data = data

        def readAllStandardOutput(self):
            data, self.data = self.data, b""
            return data

    win._fan_spec = spec
    win._fan_proc = object()
    win._fan_out, win._fan_hours, win._fan_live = [], [], {}
    try:
        win._fan_read(_Proc(f"✅ Saved: /x/fcst_gfs_mslp_f{h:03d}_20260916_1200.png\n"
                            f"ANIM_FRAME 1 {h} {png}\n".encode()))
        warm = win._fan_lookup(spec["key"])
        assert warm and warm["hours"] == {h: str(png)}, "the landed hour was not filed"
        assert warm["skip"] == set(), "the skip list belongs to the finished piece"
        assert win._fan_hours == [h]
        st = win.model_browser.payload()
        assert list(st["built"]) == [str(h)] and st["built"][str(h)].endswith("frame_001.png")
        # the same line again is not filed twice; a line for a file that is
        # not there is ignored
        win._fan_read(_Proc(f"ANIM_FRAME 1 {h} {png}\nANIM_FRAME 2 {spec['hours'][2]} /nowhere.png\n".encode()))
        assert sorted(win._fan_lookup(spec["key"])["hours"]) == [h]
    finally:
        win._fan_proc = None
        win._fan_spec = None
        win._fan_live = {}


# ---------------------------------------------------------------------------
# One model run per fan
#
# A 'Latest' fan is built a piece at a time, and every piece resolves 'Latest'
# for itself. The engines say which cycle they drew (ANIM_RUN) and the index
# holds ONE run per fan, so the hours that age out first are never rebuilt
# off the new cycle and served beside the old cycle's.
# ---------------------------------------------------------------------------
def _piece(tmp_path, name, n):
    """`n` frames on disk, the way one piece of a rota build lands them."""
    from PyQt6.QtGui import QImage
    d = tmp_path / "preview" / "forecast_maps" / "20260917" / name
    d.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        img = QImage(8, 6, QImage.Format.Format_RGB32)
        img.fill(0x101010 * (i + 1))
        assert img.save(str(d / f"frame_{i:03d}.png"))
    return d


class _LaneProc:
    """What _fan_read and _fan_done ask of the lane's process."""
    def __init__(self, data=b""):
        self.data = data

    def readAllStandardOutput(self):
        data, self.data = self.data, b""
        return data

    def deleteLater(self):
        pass


def test_a_latest_fan_is_never_two_model_runs(fan, tmp_path):
    """The replay that found it: a 129-frame fan whose pieces landed minutes
    apart. A cycle later F000-F033 aged out first and were rebuilt off 00Z
    while F036 onward were still served off 18Z — one fan whose valid time
    ran three hours BACKWARDS from F033 to F036, labeled only by F-hour."""
    import json as _json
    import time
    win, _built = fan
    spec, _why = win._fcst_anim_spec()
    key, hours = spec["key"], spec["hours"]               # F000-F024 at 6 h
    assert "--run" not in spec["command"], "this is about 'Latest'"
    old_run, new_run = "2026091618", "2026091700"
    a = _piece(tmp_path, "anim_18z_a", 2)
    b = _piece(tmp_path, "anim_18z_b", 3)
    assert win._fan_register(key, str(a), 8, command=spec["command"],
                             hours=hours[:2], asked=hours[:2],
                             run=old_run) == "filed"
    assert win._fan_register(key, str(b), 8, command=spec["command"],
                             hours=hours[2:], asked=hours[2:],
                             run=old_run) == "filed"
    warm = win._fan_lookup(key)
    assert sorted(warm["hours"]) == hours and warm["run"] == old_run

    # A cycle on: the first piece has aged past the cadence, the second —
    # built later — has not.
    idx = win._fan_index()
    old = time.time() - win._fan_refresh_s() - 60
    for h in hours[:2]:
        idx[key]["stamps"][str(h)] = old
    with open(win._fan_index_path(), "w", encoding="utf-8") as f:
        _json.dump(idx, f)
    nxt = win._fan_next_piece(spec)
    assert nxt["hours"][:2] == hours[:2]

    # The rota rebuilds it, and 'Latest' has moved on to the new cycle.
    c = _piece(tmp_path, "anim_00z_a", 2)
    assert win._fan_register(key, str(c), 8, command=nxt["command"],
                             hours=hours[:2], asked=hours[:2],
                             run=new_run) == "filed"
    warm = win._fan_lookup(key)
    assert sorted(warm["hours"]) == hours[:2], \
        "the old run's hours were served beside the new run's — two cycles, one fan"
    assert warm["run"] == new_run
    assert win._fan_next_piece(spec)["hours"][0] == hours[2], \
        "the rest of the fan must be built again, off the new run"
    mb = getattr(win, "model_browser", None)
    if mb is not None:
        mb._mode = "Forecast"
        assert mb.payload()["run_stamp"] == new_run, \
            "the page must name the run the index holds"

    # A piece that comes back on the OLD run is not filed beside the new one,
    # and neither is one of its frames as it lands.
    late = _piece(tmp_path, "anim_18z_late", 3)
    assert win._fan_register(key, str(late), 8, command=spec["command"],
                             hours=hours[2:], asked=hours[2:],
                             run=old_run) == "behind"
    assert not win._fan_register_live(key, hours[2],
                                      str(late / "frame_000.png"), run=old_run)
    assert sorted(win._fan_lookup(key)["hours"]) == hours[:2]

    # The engine's own line names the run of every frame after it.
    d = _piece(tmp_path, "anim_00z_b", 1)
    win._fan_spec, win._fan_proc = spec, object()
    win._fan_out, win._fan_hours, win._fan_live, win._fan_run = [], [], {}, ""
    try:
        win._fan_read(_LaneProc(
            f"ANIM_RUN {new_run}\n"
            f"ANIM_FRAME 0 {hours[2]} {d / 'frame_000.png'}\n".encode()))
        assert win._fan_run == new_run
        warm = win._fan_lookup(key)
        assert sorted(warm["hours"]) == hours[:3] and warm["run"] == new_run
    finally:
        win._fan_proc = None
        win._fan_spec = None
        win._fan_live = {}
        win._fan_run = ""


def test_a_piece_off_an_older_run_waits_instead_of_rendering_again(fan,
                                                                  tmp_path):
    """HRRR's newest cycle answers for F011 well before F018, so the piece
    after it can resolve 'Latest' to the cycle before. Filing it would splice
    two runs; asking again straight away would render the same hours on the
    same old run until the new one had posted. So it waits, and it is not a
    failure."""
    import time
    win, built = fan
    spec, _why = win._fcst_anim_spec()
    key, hours = spec["key"], spec["hours"]
    a = _piece(tmp_path, "anim_new", 2)
    win._fan_register(key, str(a), 8, command=spec["command"],
                      hours=hours[:2], asked=hours[:2], run="2026091700")
    piece = win._fan_next_piece(spec)
    late = _piece(tmp_path, "anim_late", len(piece["hours"]))
    win._fan_proc, win._fan_spec = _LaneProc(), piece
    win._fan_out = [f"ANIM_FRAMES_DIR {late}"]
    win._fan_hours, win._fan_live = list(piece["hours"]), {}
    win._fan_run = "2026091618"
    try:
        win._fan_done(piece, 0)
        assert win._fan_proc is None
        cool = win._fan_fail.get(key)
        assert cool and cool[2] == "behind" and cool[1] > time.time()
        assert cool[0] == 0, "an older run was booked as a failure"
        assert sorted(win._fan_lookup(key)["hours"]) == hours[:2]
        _settle(win)
        win._fan_tick()
        assert not built, "the rota went straight back for the same hours"
        mb = getattr(win, "model_browser", None)
        if mb is not None:
            mb._mode = "Forecast"
            st = mb.payload()
            assert st["rota"] == "cooldown" and "older model run" in st["rota_hint"]
    finally:
        win._fan_fail = {}
        win._fan_proc = None
        win._fan_run = ""


def test_an_hour_the_model_skipped_is_asked_for_again_a_cycle_later(fan,
                                                                   tmp_path):
    """The skip list remembers hours a model will not post (GFS F243), and it
    used to remember them for good — so one hour an engine dropped on a
    soft-caught 503 stayed a dark square for as long as the fan was kept
    fresh. A skip ages with the model's cadence now, and a new run starts
    with none."""
    import json as _json
    import time
    win, _built = fan
    spec, _why = win._fcst_anim_spec()
    key, hours = spec["key"], spec["hours"]
    d = _piece(tmp_path, "anim_gap", 2)
    win._fan_register(key, str(d), 8, command=spec["command"],
                      hours=hours[:2], asked=hours[:4], run="2026091700")
    assert win._fan_lookup(key)["skip"] == set(hours[2:4])
    assert win._fan_next_piece(spec)["hours"][0] == hours[4]

    idx = win._fan_index()
    old = time.time() - win._fan_refresh_s() - 60
    idx[key]["skip"] = {str(h): old for h in hours[2:4]}
    with open(win._fan_index_path(), "w", encoding="utf-8") as f:
        _json.dump(idx, f)
    assert win._fan_lookup(key)["skip"] == set(), "a cycle-old miss is still skipped"
    assert win._fan_next_piece(spec)["hours"][0] == hours[2]

    win._fan_register(key, str(d), 8, command=spec["command"],
                      hours=hours[:2], asked=hours[:4], run="2026091700")
    assert win._fan_lookup(key)["skip"] == set(hours[2:4])
    e = _piece(tmp_path, "anim_next_run", 2)
    win._fan_register(key, str(e), 8, command=spec["command"],
                      hours=hours[:2], asked=hours[:2], run="2026091706")
    assert win._fan_lookup(key)["skip"] == set(), \
        "a new run inherited the last run's skipped hours"


def test_a_hand_run_loop_files_under_the_run_it_drew(win, tmp_path,
                                                     monkeypatch):
    """The job runner carries the engine's ANIM_RUN line across to
    _on_anim_result, so a loop knows which cycle it drew. (It used to be FILED
    under that run as a page fan too; since the page's fans became the pane
    look, 2026-09-19, no loop a person runs is -- see
    test_fan_rota.test_no_hand_run_loop_is_filed_for_the_page.)"""
    import sys
    import frostbyte_gui as GG
    frames = tmp_path / "anim_hand"
    frames.mkdir()
    for i in range(2):
        (frames / f"frame_{i:03d}.png").write_bytes(b"\x89PNG")
    eng = tmp_path / "fake_engine.py"
    eng.write_text(
        "print('ANIM_RUN 2026091700', flush=True)\n"
        f"print('ANIM_FRAMES_DIR {frames}')\n"
        "print('ANIM_FRAME_COUNT 2')\n"
        "print('ANIM_FPS 8')\n"
        "print('ANIM_MP4 NONE', flush=True)\n", encoding="utf-8")
    got = []
    monkeypatch.setattr(win, "_on_anim_result",
                        lambda *a, **k: got.append((a, k)), raising=False)
    # the job runs here, on this thread, so its signals land before the
    # assertions do
    monkeypatch.setattr(GG.ScriptRunner, "start", lambda self: self._execute())

    class _Card:
        runner = None

        def append_log(self, *_a):
            pass
        clear_log = set_status = set_progress = mark_done = append_log

        def add_interactive(self, *_a):
            pass

    win._attach_runner(_Card(), [sys.executable, str(eng)], None, True)
    assert got, "the loop never reached the product window"
    args, kw = got[-1]
    assert args[0] == str(frames)
    assert kw.get("run") == "2026091700", \
        "the engine's run did not reach the fan index"


def test_boxology_reaches_the_forecast_slpprecip_chart(win):
    """The switch has to cover every product that draws the boxes.

    slpprecip (CONUS forecast MSLP/Thickness/Precip) grew the shading
    2026-09-18 -- it draws the same two contour families -- but the gate still
    named only `thickness`, so the checkbox was on, the CLI could do it, and
    the GUI quietly rendered a plain chart. The inverse half matters just as
    much: a product that cannot draw the boxes must not be handed a flag it
    would only ignore.
    """
    sw = win.regional_boxology
    was = sw.isChecked()
    try:
        sw.setChecked(True)
        for sub in G.BOXOLOGY_CMDS:
            cmd = []
            win._maybe_boxology(cmd, sub)
            assert cmd == ["--boxology"], f"{sub} would not draw the boxes"
        assert "slpprecip" in G.BOXOLOGY_CMDS
        for sub in ("wind300", "sbcape", "mslp", "pwat"):
            cmd = []
            win._maybe_boxology(cmd, sub)
            assert cmd == [], f"{sub} was handed a flag it cannot use"
        sw.setChecked(False)
        cmd = []
        win._maybe_boxology(cmd, "slpprecip")
        assert cmd == [], "OFF must mean no flag at all"
    finally:
        sw.setChecked(was)


def test_no_boxology_product_can_reach_a_disc_engine(win):
    """THE safety check before adding a member to BOXOLOGY_CMDS.

    arctic_forecast_maps.py and antarctica_forecast_maps.py both have a
    `slpprecip` subcommand and NEITHER accepts --boxology, so a blind append
    would abort them on an unrecognized argument rather than drop an overlay.
    They stay unreachable with it because the polar forecast row picks its
    subcommand from _FCST_POLAR_CMD, which carries none of these names. If a
    future member of BOXOLOGY_CMDS ever appears in that map, this fails
    instead of the chart.
    """
    polar = set(type(win)._FCST_POLAR_CMD.values())
    clash = sorted(set(G.BOXOLOGY_CMDS) & polar)
    assert not clash, (
        f"{clash} is both a boxology product and a POLAR subcommand; the disc "
        "engines do not accept --boxology and would abort on it")


# ---------------------------------------------------------------------------
# The HRRR's 15-minute charts: a fan whose numbers are MINUTES
# ---------------------------------------------------------------------------
def test_a_fifteen_minute_fan_counts_minutes_and_says_so(fan):
    """Evan, 2026-09-19: "add real 15-minute steps to the Charts page's time
    rail". The recipe's hours are minutes, its unit is declared, the flag is
    in the argv (and so in the key: it can never answer for an hourly fan),
    and a piece past the last quarter hour reaches BACK for its range."""
    win, _built = fan
    import frostbyte_gui as _G
    win.fcst_model.setCurrentText("HRRR")
    win.fcst_map_group.setCurrentText("Precip & Clouds")
    win.fcst_map_type.setCurrentText("15-min Reflectivity (HRRR)")
    _window(win, 0, 6)          # the slider snaps to its 6-hour step
    spec, why = win._fcst_anim_spec()
    assert spec is not None, why
    assert spec["unit"] == "min" and spec["step"] == 15
    assert spec["hours"] == list(range(15, 361, 15))
    cmd = spec["command"]
    assert cmd[cmd.index("--fhr-unit") + 1] == "min"
    assert cmd[cmd.index("--fhr") + 1] == "15-360/15"
    assert "--fhr-unit min" in spec["key"]
    assert spec["lead"] == 6, "the blend is resolved against HOURS"
    assert "+0:15" in spec["label"] and "+6:00" in spec["label"]
    # a piece hands its own window back, already in minutes
    piece, _ = win._fcst_anim_spec(a=75, b=120, lead=spec["lead"])
    assert piece["hours"] == [75, 90, 105, 120] and piece["key"] == spec["key"]
    last, _ = win._fcst_anim_spec(a=1080, b=1095, lead=18)
    assert last["hours"] == [1065, 1080]
    # the still of a minute frame is the fan's own command for that minute
    import fb_codmodels
    for mk in (getattr(win, "_still_of_fan", None), fb_codmodels._still_argv):
        if mk is None:          # the launcher's own arrives with the pane look
            continue
        still = mk(spec, 135, "2026091920")
        assert still[still.index("--fhr") + 1] == "135"
        assert "--fhr-unit" in still and "--animate" not in still
    # ...and an hourly product on the same card is untouched
    win.fcst_map_type.setCurrentText("Simulated Reflectivity (HRRR/NAM3k)")
    hourly, _ = win._fcst_anim_spec()
    assert hourly["unit"] == "h" and "--fhr-unit" not in hourly["command"]
    assert _G.SUBH_FAN_CMDS == {"refc15", "gust15"}


def test_the_page_is_told_a_minute_fans_unit_and_its_built_minutes(page, fan,
                                                                  tmp_path):
    """The index, the lookup and the payload all carry the minutes as the
    integers they are; the only new word on the wire is the unit."""
    win, mb = page
    win.fcst_model.setCurrentText("HRRR")
    win.fcst_map_group.setCurrentText("Precip & Clouds")
    win.fcst_map_type.setCurrentText("15-min Wind Gusts (HRRR)")
    _window(win, 0, 6)
    spec = _build_fan(win, tmp_path, 5, name="anim_minutes")
    _settle(win)
    st = mb.payload()
    assert st["unit"] == "min"
    assert st["hours"] == list(range(15, 361, 15))
    assert sorted(int(h) for h in st["built"]) == [15, 30, 45, 60, 75]
    assert mb._label(135) == "+2:15"
    win.fcst_map_type.setCurrentText("Simulated Reflectivity (HRRR/NAM3k)")
    assert mb.payload()["unit"] == "h"


def test_the_saved_look_stands_in_the_row_above_the_page(page):
    """Evan, 2026-09-19: "put back the option to save the analysis and
    forecast products in mesoanalysis as minimal or broadcast style."

    Nothing had removed the setting — the Charts page had hidden the column it
    stood in. Its one copy has always been at the top of the launcher rail,
    this page hides that rail (see _build_model_browser), and so the choice
    governing how this page's Generate styles a product went behind ⚙ Rows
    with it. A copy stands in the row above the page now, beside the two sides
    it governs, and it is the SAME setting: set it either place and both read
    alike."""
    from PyQt6.QtWidgets import QComboBox                        # noqa: PLC0415
    win, _mb = page
    _products(win)
    row = win._mb_mode_row
    on_row = [cb for cb in win._saved_look_combos
              if row.isAncestorOf(cb) and _on_screen(cb, win.meso_subtabs)]
    assert on_row, "the Saved-look choice is not on the Charts page's row"
    assert len(on_row) == 1, f"{len(on_row)} Saved-look combos on one row"
    cb = on_row[0]
    assert isinstance(cb, QComboBox)
    # Both positions, matched by DATA — set_saved_look syncs on that, not on
    # the label, so a combo offering only the words would silently never move.
    assert sorted(cb.itemData(i) for i in range(cb.count())) \
        == ["minimal", "tv"]
    # In the row the two sides are in, not somewhere else on the page.
    assert cb.parentWidget() is win._mb_ana_btn.parentWidget()
    was = win.saved_look()
    try:
        win.set_saved_look("tv")
        assert cb.currentData() == "tv", "the row's copy ignored the setting"
        cb.setCurrentIndex(cb.findData("minimal"))
        assert win.saved_look() == "minimal", "the row's copy is a second setting"
        assert all(c.currentData() == "minimal"
                   for c in win._saved_look_combos)
    finally:
        win.set_saved_look(was)


def test_minimal_is_the_look_an_install_with_no_answer_gets(tmp_path):
    """"default is minimal" (Evan, 2026-09-19). Minimal is what the app draws
    everywhere it draws — Browse, the Charts page, the pre-built frames — so a
    saved file that matches what you were looking at is the unsurprising
    answer, and the broadcast plate is the deliberate pick. Only the word "tv"
    asks for the plate: an absent key, a nonsense one or no settings file at
    all all mean minimal.

    Read off _load_settings itself rather than the shared window: this module's
    window is loaded once and every later test reads the state it came up
    with."""
    class _Bare:
        """Just enough of the app for _load_settings to run against a file.

        It only ever WRITES attributes on self; the handful it reads are the
        class's own constants and one classmethod, none of them widgets, so
        the fallback below covers the lot without building a window."""

        def __init__(self, path):
            self._path = str(path)

        def _config_path(self):
            return self._path

        def __getattr__(self, name):
            return getattr(G.WeatherLauncherApp, name)

    assert G.WeatherLauncherApp.saved_look(_Bare(tmp_path)) == "minimal", \
        "with nothing loaded at all, the default is not minimal"
    for stored, want in (({}, "minimal"),
                         ({"saved_look": "tv"}, "tv"),
                         ({"saved_look": "minimal"}, "minimal"),
                         ({"saved_look": "broadcast"}, "minimal")):
        cfg = tmp_path / "settings.json"
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump(stored, f)
        bare = _Bare(cfg)
        G.WeatherLauncherApp._load_settings(bare)
        assert bare._saved_look_pref == want, stored
        assert G.WeatherLauncherApp.saved_look(bare) == want, stored
