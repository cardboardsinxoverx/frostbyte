"""The specialty hub's rail layout: controls in a left column, the shared
map beside them, sections that fold.

The map is ONE panel for seven sub-tabs, so each tab borrows it in turn —
most of these tests are about that hand-off, because a map left behind in
the wrong host is a tab with a blank right half.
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

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtCore import QEvent, QPointF, Qt                   # noqa: E402
from PyQt6.QtGui import QMouseEvent                            # noqa: E402
from PyQt6.QtWidgets import (QApplication, QFrame, QLabel,     # noqa: E402
                             QPushButton, QWidget)

# Meteograms is not here because it is not a tab any more -- its four rows
# are Aviation's "Station Time Series" section now (see test_specialty_merge).
ALL = ("Tropical", "Aviation", "Space & Astro",
       "Climate", "Hydrology", "Snow")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(app):
    w = G.WeatherLauncherApp()
    yield w
    w.close()


def _goto(win, name):
    sub = win.specialty_subtabs
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    sub.setCurrentIndex(names.index(name))
    QApplication.processEvents()


def _is_hdr(w):
    return (w.findChild(QLabel, "Header") is not None
            and w.findChild(QFrame, "AccentTick") is not None)


def _sections(card):
    """[(header, body)] in layout order — _collapsify_rail puts each group
    directly after the header that introduces it."""
    lay = card.layout()
    out, pending = [], None
    for i in range(lay.count()):
        w = lay.itemAt(i).widget()
        if w is None:
            continue
        if _is_hdr(w):
            pending = w
        elif pending is not None:
            out.append((pending, w))
            pending = None
    return out


def _click(hdr):
    hdr.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(4, 4),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))


# --------------------------------------------------------------------------
# the layout
# --------------------------------------------------------------------------
def test_every_sub_tab_is_rail_style(win):
    for name in ALL:
        assert name in win._specialty_rail_tabs, name
        assert name in win._specialty_rail_hosts, name
        assert name in win._specialty_rail_cards, name


def test_the_map_reaches_every_tab(win):
    """One panel, eight tabs. It must land in the right host each time, not
    only on the tab it was first written for."""
    for name in ALL:
        _goto(win, name)
        assert win._specialty_panel.parentWidget() is \
            win._specialty_rail_hosts[name], name


def test_the_map_expands_beside_the_rail(win):
    """Above the tabs it was pinned to 330 because it shared the page with
    the rows. Beside a rail it has the column to itself, and a fixed height
    that survived the move would waste the rest."""
    _goto(win, "Tropical")
    assert win._specialty_panel.maximumHeight() > 330


def test_the_hand_off_survives_repetition(win):
    """Reparenting is the kind of thing that works once and leaks on the
    fourth pass."""
    for _ in range(4):
        for name in ("Tropical", "Climate", "Snow"):
            _goto(win, name)
            assert win._specialty_panel.parentWidget() is \
                win._specialty_rail_hosts[name]


def test_the_top_hub_card_is_out_of_the_way(win):
    """With every tab rail-style the old strip above the tabs has nothing to
    show. It stays built (it is the fallback for a tab not in the rail list)
    but must not take space."""
    _goto(win, "Tropical")
    assert win._specialty_card.isHidden()


def test_the_rail_rows_fit_the_column(win):
    """fb_railform frees the widths the rows were given for a full-width
    page. A control still demanding 260px drags the scroller past its frame,
    and the scrollbar lands ON TOP of the clipped edge."""
    usable = win._RAIL_W - 28
    for name in ALL:
        card = win._specialty_rail_cards[name]
        wide = [w for w in card.findChildren(QLabel)
                if w.minimumWidth() > usable]
        assert not wide, f"{name}: {len(wide)} control(s) wider than the rail"


def _block_of(w):
    """The RailBlock that holds `w`, or None."""
    node = w.parentWidget()
    while node is not None and node.objectName() != "RailBlock":
        node = node.parentWidget()
    return node


def test_every_row_is_a_block(win):
    """Each product reads as one bordered form (fb_railform), not a wrap
    that folded wherever the column width cut it. Evan, 2026-09-06:
    "reorganize and redone completely... it's very sloppy." """
    for name in ALL:
        card = win._specialty_rail_cards[name]
        for _hdr, body in _sections(card) or [(None, None)]:
            if body is None:
                continue
            for blk in [c for c in body.findChildren(QWidget)
                        if c.parentWidget() is body]:
                assert blk.objectName() == "RailBlock", \
                    f"{name}: a bare row survived the re-set"


def test_the_block_still_names_itself_in_its_head_row(win):
    """The tag stays up top, which is how you tell one block from the next
    when they are stacked in a column."""
    blk = _block_of(win.trop_storm_id)
    assert blk is not None
    head = blk.layout().itemAt(0).layout()
    assert head is not None, "no head row"
    kids = [head.itemAt(i).widget() for i in range(head.count())]
    assert any(isinstance(w, QLabel) and w.text() == "Storm Tracker"
               for w in kids), "the product tag left the head row"


def test_every_product_has_a_generate_of_its_own(win):
    """Each block runs itself, from a button in its own head row.

    The rail spent a while with NO Generate in it at all — one button under
    the product display, aimed at whichever row you last clicked. That bar
    is still there and still says what it will run, but it cannot be the
    only way in: the rail scrolls and the bar does not, so a reader sitting
    on Trop Outlook read "⟳ Generate Storm tracker" under the globe with no
    button beside the controls they had just set. Evan, 2026-09-17:
    "generate buttons, for each thing."
    """
    _goto(win, "Tropical")
    rows = win._run_rows.get("Tropical") or []
    assert rows, "Tropical registered no rows"
    missing = []
    for row, label, _fn, _gate in rows:
        if not [b for b in row.findChildren(QPushButton)
                if b.text().strip() == "Generate" and not b.isHidden()]:
            missing.append(label)
    assert not missing, f"no Generate in the rail for: {missing}"


def test_the_bar_under_the_display_is_out_of_the_scroller_entirely(win):
    """The shared bar survives the per-row buttons, and keeps its own
    promise: it is OUTSIDE the scroll area, so no amount of folding or
    scrolling can put a Generate out of reach."""
    _goto(win, "Tropical")
    btn = win._run_btns["Tropical"]
    rail = win._specialty_rail_scrolls["Tropical"]
    assert not rail.isAncestorOf(btn), "the action is inside the scroller"
    assert btn.text().startswith("⟳ Generate ")


def test_a_rows_own_generate_runs_it_and_aims_the_bar(win, monkeypatch):
    """Press the Wind Shear block's button and two things must happen: the
    shear map is spawned, and the bar under the globe stops saying
    "⟳ Generate Storm tracker" — two controls disagreeing about what just
    ran is worse than either of them alone."""
    _goto(win, "Tropical")
    rows = win._run_rows["Tropical"]
    btns = win._row_run_btns["Tropical"]
    idx = next(i for i, (_r, lab, _f, _g) in enumerate(rows)
               if lab == "Wind shear")
    spawned = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, *a, **kw: spawned.append(cmd))
    win._set_active_run_row("Tropical", 0)
    btns[idx].click()
    assert spawned, "the row's Generate ran nothing"
    assert any("shear" in str(part) for part in spawned[0]), spawned[0]
    assert win._active_run_row["Tropical"] == idx
    assert win._run_btns["Tropical"].text().endswith("Wind shear")


def test_a_tag_less_overflow_row_folds_into_its_product(win):
    """The meso animation strip and the cross-section model strip were
    written as second _hrow calls only because one line ran out of tab.
    On the rail each is HALF of a product, so it merges into the block
    above it — one card, one Generate."""
    assert _block_of(win.cross_model) is _block_of(win.cross_start)


def test_the_hurricane_models_left_the_rail_for_a_page_of_their_own(win):
    """Evan, 2026-09-18: the Meso Model block "should be a subtab 'Tropical
    Models' within the tropical tab ... where the products already exist
    instead of making them on demand". The widgets stay (they are the state
    the page and on_run_meso read, and the storm picker aims meso_storm) but
    in a hidden holder; the rail has no such row and no such Generate."""
    tabs = win.trop_subtabs
    assert [tabs.tabText(i) for i in range(tabs.count())] == ["Storms", "Tropical Models"]
    assert tabs.widget(1) is win.trop_models
    labels = [lab for _r, lab, _f, _g in win._run_rows["Tropical"]]
    assert "Meso model" not in labels and "Storm tracker" in labels
    card = win._specialty_rail_cards["Tropical"]
    for w in (win.meso_storm, win.meso_model, win.meso_product, win.meso_fhr):
        assert not card.isAncestorOf(w)
        assert win._meso_holder.isAncestorOf(w)
    assert win._meso_holder.isHidden()
    # the page follows the picker that aims every storm row
    win._apply_active_storm("AL052026", "ERIN")
    # (the bare id: ERIN is not in the tab's live list, which is where the
    # page takes names from)
    state = win.trop_models.payload()
    assert state["region"] == "AL052026"
    assert state["regions"][0]["code"] == "AL052026"


# --------------------------------------------------------------------------
# folding
# --------------------------------------------------------------------------
def test_the_dense_tab_folds_all_but_its_first_section(win):
    """Thirteen rows wrapped into 268px is 2218px of rail — three screens,
    with eleven of the thirteen products below the fold. Folding the rest is
    what makes the column worth having on Tropical."""
    secs = _sections(win._specialty_rail_cards["Tropical"])
    assert len(secs) >= 3, "Tropical has three sections"
    assert not secs[0][1].isHidden(), "the first section stays open"
    assert all(b.isHidden() for _h, b in secs[1:]), "the rest start folded"


def test_a_sparse_tab_is_left_open(win):
    """Four rows fit the column with room over; folding them would hide
    something for no reason.

    Aviation was on this list until the Meteograms rows moved in and took
    it to seven blocks. It is pinned by the test below instead — which is
    the same promise, kept the only way a dense tab can keep it."""
    for name in ("Space & Astro", "Climate"):
        for _h, b in _sections(win._specialty_rail_cards[name]):
            assert not b.isHidden(), name


def test_the_merge_folded_only_what_it_brought(win):
    """Aviation went from three blocks to seven when Meteograms folded into
    it, which is over the line where _collapsify_rail starts closing
    sections. Where that fold LANDS is the whole question: a merge that
    hides a row somebody was already using every day has charged the people
    who were here first for a convenience they did not ask for. So the
    rows Aviation already had are one open section, and the four that
    arrived are the one that starts closed."""
    secs = _sections(win._specialty_rail_cards["Aviation"])
    assert len(secs) == 2, "Aviation is two sections: what flies, and what logs"
    assert not secs[0][1].isHidden(), \
        "the rows Aviation already had must not start folded"
    assert secs[1][1].isHidden(), "the arrivals start folded"
    labels = [lab for _row, lab, _fn, _gate in win._run_rows["Aviation"]]
    assert labels[:3] == ["Skew-T", "Cross-section", "AIR/SIGMETs"], labels


def test_a_section_folds_and_unfolds_on_click(win):
    secs = _sections(win._specialty_rail_cards["Tropical"])
    hdr, body = secs[0]
    was = body.isHidden()
    _click(hdr)
    assert body.isHidden() is not was, "a click toggles it"
    _click(hdr)
    assert body.isHidden() is was, "and toggles it back"


def test_the_header_says_which_way_it_is(win):
    """A folded section with no marker is a section that looks missing."""
    for hdr, body in _sections(win._specialty_rail_cards["Tropical"]):
        text = hdr.findChild(QLabel, "Header").text()
        want = "▸ " if body.isHidden() else "▾ "
        assert text.startswith(want), f"{text!r} vs hidden={body.isHidden()}"


def test_folding_does_not_destroy_the_controls(win):
    """The rows are moved into a group widget, not rebuilt. If the regroup
    dropped one, the Generate handlers would fail at run time — long after
    anything here would have caught it."""
    for attr in ("trop_storm_id", "meso_storm", "tcdiag_storm", "tcace_target",
                 "tcdisc_storm", "recon_storm", "trop_outlook_basin",
                 "shear_basin", "sst_basin", "wave_product", "bathy_loc",
                 "astro_loc", "spacewx_product", "radiohf_product",
                 "snow_product", "hydro_gauge_loc", "windrose_icao"):
        assert hasattr(win, attr), attr


def test_the_auto_switch_survived_the_move(win):
    """It lives in the Active Storm section, which is now inside a foldable
    group — and it is what the whole tropical build schedule hangs off."""
    assert hasattr(win, "trop_auto")
    assert win.trop_auto.isChecked()


def test_the_map_can_still_be_hidden(win):
    """The hub strip carried a Hide map button and every rail tab hides that
    strip. Losing a control to a layout change is the kind of regression
    nobody reports — they just stop being able to do the thing."""
    _goto(win, "Tropical")
    page = win.specialty_subtabs.currentWidget()
    btns = [b for b in page.findChildren(QPushButton)
            if b.text() in ("Hide map", "Show map")]
    assert btns, "no map toggle on a rail tab"
    # the PANE, not the view inside it: the map area grew a Generate bar
    # under the map (see _build_specialty_rail), and Hide map takes both
    tog, host = btns[0], win._specialty_rail_panes["Tropical"]
    assert not host.isHidden()
    tog.click()
    assert host.isHidden(), "Hide map did not hide the map"
    assert tog.text() == "Show map"
    tog.click()
    assert not host.isHidden()
    assert tog.text() == "Hide map"


def test_every_tab_has_its_own_toggle(win):
    """One shared button would hide the map on the tab you left."""
    seen = set()
    for name in ALL:
        _goto(win, name)
        page = win.specialty_subtabs.currentWidget()
        btns = [b for b in page.findChildren(QPushButton)
                if b.text() in ("Hide map", "Show map")]
        assert len(btns) == 1, f"{name}: {len(btns)} toggles"
        assert id(btns[0]) not in seen, f"{name} shares its toggle"
        seen.add(id(btns[0]))


# --------------------------------------------------------------------------
# hiding the map gives the tab its original shape back
# --------------------------------------------------------------------------
def _toggle_btn(win, name):
    """The tab's map toggle, with the map put back on first.

    The win fixture is module-scoped, so a test that fails half way through a
    toggle would otherwise hand the next one a hidden map and a second,
    unrelated failure.
    """
    _goto(win, name)
    page = win.specialty_subtabs.currentWidget()
    btn = [b for b in page.findChildren(QPushButton)
           if b.text() in ("Hide map", "Show map")][0]
    if win._specialty_rail_panes[name].isHidden():
        btn.click()
        QApplication.processEvents()
    return btn


def test_hiding_the_map_widens_the_controls(win):
    """Evan: "when I hide it make all this appear like it used to." Hiding
    the map used to leave a 268px column marooned in a 1900px tab — every
    compromise the narrow column asks for and nothing it buys."""
    tog = _toggle_btn(win, "Tropical")
    rail = win._specialty_rail_scrolls["Tropical"]
    assert rail.maximumWidth() == win._RAIL_W
    tog.click()
    QApplication.processEvents()
    assert rail.maximumWidth() > win._RAIL_W, "the rail stayed a column"
    tog.click()
    QApplication.processEvents()
    assert rail.maximumWidth() == win._RAIL_W, "and narrows again"


def test_the_wide_layout_opens_every_section(win):
    """Folding exists because thirteen wrapped rows do not fit a column.
    Across the full width they do, so hiding a section would be hiding it
    for no reason."""
    tog = _toggle_btn(win, "Tropical")
    card = win._specialty_rail_cards["Tropical"]
    secs = win._rail_sections(card)
    assert any(b.isHidden() for _h, b in secs), "starts partly folded"
    tog.click()
    QApplication.processEvents()
    assert all(not b.isHidden() for _h, b in win._rail_sections(card))
    tog.click()
    QApplication.processEvents()
    assert any(b.isHidden() for _h, b in win._rail_sections(card)), \
        "the fold comes back with the column"


def test_the_wide_layout_keeps_the_form(win):
    """Wide mode used to re-flow the rows into their pre-rail shape, because
    the narrow column was a crushed version of a full-width design. The
    blocks ARE the design now, so hiding the map only relaxes the column —
    to _RAIL_WIDE_W, not the whole tab: a text field the width of a 1900px
    window is not a bigger convenience, it is a longer walk to Generate."""
    tog = _toggle_btn(win, "Tropical")
    rail = win._specialty_rail_scrolls["Tropical"]
    tog.click()
    QApplication.processEvents()
    assert rail.maximumWidth() == win._RAIL_WIDE_W, \
        "wide mode should relax the column to the wide cap"
    blk = _block_of(win.trop_storm_id)
    assert blk is not None and blk.objectName() == "RailBlock", \
        "the block form dissolved in wide mode"
    tog.click()
    QApplication.processEvents()
    assert rail.maximumWidth() == win._RAIL_W
    assert _block_of(win.trop_storm_id) is blk, \
        "the narrow column rebuilt the block instead of keeping it"


def test_the_toggle_round_trips_on_every_tab(win):
    for name in ALL:
        tog = _toggle_btn(win, name)
        host = win._specialty_rail_panes[name]
        assert not host.isHidden(), name
        tog.click()
        QApplication.processEvents()
        assert host.isHidden(), name
        assert tog.text() == "Show map", name
        tog.click()
        QApplication.processEvents()
        assert not host.isHidden(), name
        assert tog.text() == "Hide map", name


# --------------------------------------------------------------------------
# findability: a product you can search for has to end up ON SCREEN
# --------------------------------------------------------------------------
def _card_holding(win, w):
    for name, card in win._specialty_rail_cards.items():
        if card.isAncestorOf(w):
            return name
    return None


def test_bathymetry_is_on_the_hydrology_tab(win):
    """Evan searched for bathymetry, was taken to Tropical, and could not
    find it — it was the last row of a folded section on the densest tab in
    the app. It sits with the other water-depth question now."""
    assert _card_holding(win, win.bathy_product) == "Hydrology"
    assert _card_holding(win, win.bathy_loc) == "Hydrology"


def test_the_palette_lands_on_the_tab_that_holds_the_row(win):
    """The reveal closure names 'Specialty Plots'; _reveal_subtabs is what
    picks the sub-tab, off the anchor's own ancestry. Moving a row must not
    need the index edited to match."""
    _goto(win, "Tropical")
    entry = next(e for e in win._build_product_index()
                 if e["title"] == "Bathymetry (Seabed Depth)")
    entry["reveal"](False)
    QApplication.processEvents()
    assert win._sub_tab_name(win.specialty_subtabs) == "Hydrology"


def test_revealing_a_row_opens_the_section_it_is_folded_inside(win):
    """A folded section's body is HIDDEN, so a reveal into one used to change
    the tab, arm the control and flash a widget nobody could see. Ocean/SST
    is the second section on Tropical, which _collapsify_rail closes."""
    _goto(win, "Tropical")
    card = win._specialty_rail_cards["Tropical"]
    body = next(b for _h, b in _sections(card) if b.isAncestorOf(win.sst_basin))
    body.setVisible(False)
    win._set_section_chevron(
        next(h for h, b in _sections(card) if b is body), False)
    assert body.isHidden()

    entry = next(e for e in win._build_product_index()
                 if e["title"] == "Ocean Temps & Currents (SST)")
    entry["reveal"](False)
    QApplication.processEvents()
    assert not body.isHidden(), "the section stayed folded over the anchor"
    hdr = next(h for h, b in _sections(card) if b is body)
    assert hdr.findChild(QLabel, "Header").text().startswith("▾ ")


def test_a_hub_aim_opens_the_section_it_flashes_into(win):
    """Same defect from the other direction: clicking a basin on the hub map
    aims the Basin Environment rows, and flashing a hidden row is a click
    that visibly does nothing."""
    _goto(win, "Tropical")
    card = win._specialty_rail_cards["Tropical"]
    row = win._specialty_named_rows["waves"]
    body = next(b for _h, b in _sections(card) if b.isAncestorOf(row))
    body.setVisible(False)
    assert body.isHidden()
    win._flash_row(row)
    assert not body.isHidden()


def test_merged_rows_survive_a_real_event_loop(win):
    """The rail's merge pass must not leave the Generate bar holding a
    destroyed widget.

    _fit_specialty_rails folds a tag-less overflow row into the block above
    it and calls deleteLater() on the shell. Two products spread their
    controls over two _hrow calls and register the SECOND one -- Aviation's
    Cross-section and Tropical's Meso model -- so the registry named exactly
    the widgets that pass destroys.

    THIS IS WHY THE TEST FLUSHES DeferredDelete BY HAND. Qt reaps a
    deleteLater() only inside a real event loop; QApplication.processEvents()
    does not deliver DeferredDelete, so under pytest those rows stayed alive
    and the defect was invisible. In the running app they were destroyed, and
    eventFilter -- which walks every registered row on every mouse press --
    raised RuntimeError out of a Qt event handler on the first click anywhere
    on this tab. Do not "simplify" this to processEvents().
    """
    from PyQt6.QtCore import QCoreApplication

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()

    dead = [(tab, label)
            for tab, rows in (win._run_rows or {}).items()
            for row, label, _fn, _gate in rows
            if _destroyed(row)]
    assert not dead, f"Generate bar holds destroyed rows: {dead}"


def _destroyed(w):
    if w is None:
        return False
    try:
        w.objectName()
        return False
    except RuntimeError:
        return True


def test_every_registered_row_clicks_without_raising(win):
    """A press on any rail row points the bar at that row and names it.

    The regression this guards is not cosmetic: eventFilter runs for every
    mouse press in the window, so one stale entry in _run_rows took the whole
    app down on the next click, whichever row was clicked.
    """
    from PyQt6.QtCore import QCoreApplication

    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QApplication.processEvents()

    checked = 0
    for tab, rows in (win._run_rows or {}).items():
        for row, label, _fn, _gate in rows:
            ev = QMouseEvent(QEvent.Type.MouseButtonPress,
                             QPointF(5, 5), QPointF(5, 5),
                             Qt.MouseButton.LeftButton,
                             Qt.MouseButton.LeftButton,
                             Qt.KeyboardModifier.NoModifier)
            win.eventFilter(row, ev)          # raised RuntimeError before
            btn = win._run_btns.get(tab)
            assert btn is not None, f"{tab} has rows but no Generate bar"
            assert btn.text() == "⟳ Generate " + label
            checked += 1
    assert checked >= 28, f"only {checked} rows registered — did a tab lose its bar?"


# --------------------------------------------------------------------------
# Hydrology: the map slot shows the river product, and the rows' Map
# buttons swap it rather than opening windows
# --------------------------------------------------------------------------
def _fake_gauges(n=600):
    import random
    rnd = random.Random(7)
    cats = ["major", "moderate", "minor", "action"] + ["no_flooding"] * 20
    return [{"lid": f"G{i:04d}", "name": f"Gauge {i}",
             "lat": rnd.uniform(25, 49), "lon": rnd.uniform(-124, -67),
             "obs_cat": rnd.choice(cats), "fcst_cat": rnd.choice(cats),
             "flow": rnd.lognormvariate(0, 2)} for i in range(n)]


@pytest.fixture
def hydro(win, monkeypatch):
    """The Hydrology tab with its river map hosted and fed a fixed gauge set
    (no cache read, no NWPS fetch), put back the way it was afterwards so
    the tests above that count on the shared picker keep their premise."""
    import time
    import sector_map
    import hydro_maps
    gauges = _fake_gauges()
    monkeypatch.setattr(sector_map, "load_hydro_gauges", lambda: gauges)
    monkeypatch.setattr(hydro_maps, "fetch_gauges", lambda *a, **k: gauges)
    monkeypatch.setattr(sector_map, "hydro_cache_stamp", lambda: time.time())
    # Whatever the saved settings restored into the rail: the tests below
    # start from the whole CONUS, observed.
    win.hydro_region.setCurrentText("CONUS")
    win.hydro_product.setCurrentText("Flood status (observed)")
    win._hydro_map_ready = True
    _goto(win, "Hydrology")
    panel = win.hydro_map_panel
    # The launcher under test is never shown, so the panel's first-show
    # load never fires on its own; warm() is the boot splash's way in.
    panel.warm()
    for _ in range(300):
        QApplication.processEvents()
        if panel._gauges is not None:
            break
        time.sleep(0.02)
    assert panel._gauges is not None, "the gauge load never landed"
    yield win, panel
    win._hydro_view = "flood"
    win._hydro_map_ready = False
    panel.set_pick_mode("flood")
    win.hydro_region.setCurrentText("CONUS")
    win.hydro_product.setCurrentText("Flood status (observed)")
    # Off the host and hidden, the way a widget leaves a layout for good;
    # the next test's _hydro_map_host puts the same panel back and shows it.
    panel.setParent(None)
    panel.hide()
    win._rehome_specialty_map()
    QApplication.processEvents()


def _boxes(panel):
    import sector_map
    return [it for it in panel.scene.items()
            if isinstance(it, sector_map.SectorBoxItem)]


def test_hydrology_opens_on_the_river_map(hydro):
    """Evan: "the river flood/streamflow section should be the default
    display." The slot holds the live product -- the gauges themselves,
    with hydro_maps' regions as boxes -- and the shared picker stays out."""
    win, panel = hydro
    host = win._specialty_rail_hosts["Hydrology"]
    assert panel.parentWidget() is host
    assert win._specialty_panel.parentWidget() is not host
    assert sorted(b.label for b in _boxes(panel)) == sorted(
        n for n in panel.regions if n != "CONUS")


def test_a_region_box_frames_it_and_aims_the_combo(hydro):
    """...then you're able to click on smaller sectors like you can on the
    flat sat products. A click drills the map into the region and the
    rail's Region combo follows, so Generate files what is on screen."""
    win, panel = hydro
    win.hydro_region.setCurrentText("CONUS")
    QApplication.processEvents()
    box = next(b for b in _boxes(panel) if b.label == "Northeast")
    box.activate(box.sceneBoundingRect().center())
    QApplication.processEvents()
    assert panel.frame_name() == "Northeast"
    assert win.hydro_region.currentText() == "Northeast"
    assert _boxes(panel) == [], "a framed region has nothing to drill into"
    assert not panel.back_btn.isHidden()
    panel.go_back()
    QApplication.processEvents()
    assert panel.frame_name() == "CONUS"
    assert win.hydro_region.currentText() == "CONUS", \
        "← CONUS moved the map and left the combo on the region"


def test_the_rail_combos_drive_the_map(hydro):
    win, panel = hydro
    win.hydro_region.setCurrentText("West")
    QApplication.processEvents()
    assert panel.frame_name() == "West"
    win.hydro_product.setCurrentText("Streamflow")
    QApplication.processEvents()
    assert panel._product == "streamflow"
    win.hydro_product.setCurrentText("Flood status (observed)")
    win.hydro_region.setCurrentText("CONUS")
    QApplication.processEvents()
    assert panel.frame_name() == "CONUS"


def test_the_gauge_map_button_swaps_the_slot_not_a_window(hydro):
    """The Single River Gauge row's 🗺 Map used to open a modal picker. It
    puts the same map into gauge mode in place: no region boxes, a click
    picks the nearest gauge into the box, ← River map comes back."""
    win, panel = hydro
    win.on_hydro_gauge_map()
    QApplication.processEvents()
    assert win._hydro_view == "gauge"
    assert panel._pick_mode == "gauge"
    assert _boxes(panel) == []
    assert not panel.isHidden()
    # Generate under the map now names the row the view serves.
    rows = win._run_rows["Hydrology"]
    assert rows[win._active_run_row["Hydrology"]][1] == "River gauge"
    sp = panel._panel.pos_for(-95.0, 38.0)
    panel._hover_boxes_update(sp)
    panel._on_catcher_click(sp)
    QApplication.processEvents()
    assert win.hydro_gauge_loc.text().startswith("G")
    win._set_hydro_view("flood")
    QApplication.processEvents()
    assert panel._pick_mode == "flood"
    assert _boxes(panel)
    assert rows[win._active_run_row["Hydrology"]][1] == "River flood"


def test_map_brings_a_hidden_map_pane_back(hydro):
    """A control whose whole effect is in the map pane must not act on a
    pane Hide map has put away."""
    win, panel = hydro
    tog = win._specialty_map_toggles["Hydrology"]
    tog.click()
    QApplication.processEvents()
    assert win._specialty_rail_panes["Hydrology"].isHidden()
    win.on_hydro_gauge_map()
    QApplication.processEvents()
    assert not win._specialty_rail_panes["Hydrology"].isHidden()
    assert tog.text() == "Hide map"
    win._set_hydro_view("flood")


def test_the_picker_still_serves_the_other_tabs(hydro):
    win, panel = hydro
    _goto(win, "Snow")
    assert win._specialty_panel.parentWidget() is \
        win._specialty_rail_hosts["Snow"]
    _goto(win, "Hydrology")
    assert panel.parentWidget() is win._specialty_rail_hosts["Hydrology"]


# ---------------------------------------------------------------------------
# The rail reads plainly (2026-09-23): fields say what they are, a field
# shows only for the choice that reads it, and menus show words, not argv.
# ---------------------------------------------------------------------------
def _shown(w):
    """Shown as far as the rail is concerned: neither it nor the line it was
    laid out on is hidden. (isVisible also asks whether the TAB is current.)"""
    p = w.parentWidget()
    return not w.isHidden() and not (
        p is not None and p.objectName() == "Row" and p.isHidden())


def test_the_wind_rose_asks_for_a_storm_only_when_it_needs_one(win):
    src = win.windrose_source
    was = src.currentIndex()
    try:
        src.setCurrentIndex(src.findData("asos"))
        assert not _shown(win.windrose_storm) and not _shown(win.windrose_year)
        assert win.windrose_storm._fb_caption.isHidden(), \
            "the caption outlived its field"
        src.setCurrentIndex(src.findData("blend"))
        assert _shown(win.windrose_storm) and _shown(win.windrose_year)
        assert G._combo_code(src) == "blend", "the engine still gets its code"
    finally:
        src.setCurrentIndex(was)


def test_a_skew_t_shows_only_the_fields_its_type_reads(win):
    t = win.skewt_type
    was = t.currentText()
    try:
        t.setCurrentText("Analysis")
        assert not any(_shown(w) for w in (win.skewt_time, win.skewt_model,
                                           win.skewt_fhr))
        t.setCurrentText("Observed")
        assert _shown(win.skewt_time) and not _shown(win.skewt_fhr)
        t.setCurrentText("Forecast")
        assert _shown(win.skewt_model) and _shown(win.skewt_fhr)
        assert not _shown(win.skewt_time)
    finally:
        t.setCurrentText(was)


def test_menus_show_words_and_hand_the_engine_its_code(win):
    for combo, code in ((win.spacewx_chart, "bands"),
                        (win.radiohf_product, "grayline"),
                        (win.spacewx_hemi, "south")):
        was = combo.currentIndex()
        try:
            combo.setCurrentIndex(combo.findData(code))
            assert combo.currentText() != code, combo.currentText()
            assert G._combo_code(combo) == code
        finally:
            combo.setCurrentIndex(was)
    # a menu of one is not a choice
    assert win.spacewx_product.isHidden()


def test_an_old_saved_code_restores_onto_its_new_words(win):
    """A settings file from before the menus had words holds "grayline"."""
    combo = win.radiohf_product
    was = combo.currentIndex()
    try:
        win._apply_ui_state({"Specialty Plots": {
            "@radiohf_product": ["combo", "grayline"]}})
        assert G._combo_code(combo) == "grayline", combo.currentText()
    finally:
        combo.setCurrentIndex(was)


def test_every_caption_lines_its_field_up(win):
    """A captioned field starts where its neighbors do, block by block."""
    for name, card in win._specialty_rail_cards.items():
        for cap in card.findChildren(QLabel):
            if cap.minimumWidth() == G.CAPTION_MIN_W:
                assert cap.text() and not cap.text().endswith(":"), \
                    (name, cap.text())
