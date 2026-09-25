"""The Mesoanalysis tab: SPC-shaped browsing over FrostByte's engines.

THE RULES THESE PIN.

1. It is a BROWSER, not a launcher. Tabs are parameter categories, every
   parameter is a button, and there is no dropdown and no Generate. The moment
   one of those creeps back the window has turned into the Regional Maps tab
   with extra steps, which is the thing it exists to not be.

2. Opening it must render NOTHING. Prefetch is gated on a real click, not on
   "a parameter is highlighted" -- the default parameter is checked at
   construction so the window opens with something selected, and gating on that
   meant merely opening the window pulled twenty model fields off THREDDS.

3. Renders are STRICTLY SERIAL. The adapters re-point weather_maps by mutating
   its module globals, so two in flight would stomp each other's EXTENT and
   fetchers and draw two wrong charts, silently. One worker, always.

4. A user click JUMPS the prefetch queue. Prefetch exists to make browsing feel
   instant; if it can make you wait behind twenty background jobs for the chart
   you actually clicked, it has made things worse than no prefetch at all.

5. The cache key carries EVERY input. Same parameter at a different region,
   sector or render switch is a different chart. A key that forgot one would
   serve a stale image under the right label -- the failure mode with no
   symptom.

6. The US sector list spans two engines, and the RAP-only parameters GREY OUT
   on a GFS sector rather than vanishing. A button that disappears reads as a
   bug; one that greys out reads as a fact about the data.

7. Pop out and put back REPARENT one panel; they never build a second. A second
   panel would mean a second cache and a second render queue racing the first
   through one shared engine (see 3), so the cache, the queue and the chart on
   screen all have to survive the round trip intact.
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
import base64
import os
import re
import sys
import time

# Qt first, at module scope: the platform plugin is chosen before frostbyte_gui
# imports, and the QApplication exists before the first widget.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt                          # noqa: E402
import pytest                                            # noqa: E402
from PyQt6.QtCore import (Qt, QBuffer, QEvent,           # noqa: E402
                          QIODevice, QProcess, pyqtSignal)
from PyQt6.QtGui import QColor, QPixmap                  # noqa: E402
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox,  # noqa: E402
                             QLabel, QPushButton, QTabBar, QWidget)

import fb_mapwin                                         # noqa: E402
import frostbyte_gui                                     # noqa: E402
from interactive_viewer import Page                      # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_owner = None


def owner():
    """The main window, built once — it costs seconds."""
    global _owner
    if _owner is None:
        _owner = frostbyte_gui.WeatherLauncherApp()
    return _owner


@pytest.fixture(scope="session", autouse=True)
def _put_the_owner_down():
    """Take the launcher apart at the END of the session, in an order Qt
    can survive.

    Left to the interpreter's own teardown this module reported every test
    passing and then dumped core, which is a broken CI signal whatever the
    results line says. Two reasons, both about order:

      * A QWebEngineProfile must outlive the pages on it. Python's exit
        dropped the last reference to the window while its web views were
        still alive -- "Release of profile requested but WebEnginePage
        still not deleted. Expect troubles!", and then the trouble.
      * A QProcess destroyed while its child runs prints exactly that and
        leaves the child running. This suite flips live Auto switches, so
        real chart and globe builds get spawned; they used to outlive
        pytest entirely.

    So: kill the children, close the window, and flush DeferredDelete by
    hand (a deleteLater with no event loop left to run it is a no-op --
    see the same rule in the app's own teardown) while the QApplication is
    still standing."""
    yield
    global _owner
    w, _owner = _owner, None
    if w is None:
        return
    for proc in w.findChildren(QProcess):
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()
            proc.waitForFinished(2000)
    w.close()
    w.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()


@pytest.fixture
def win():
    """A FRESH map window per test, with rendering stubbed out, and with
    MesoPanel._globe_click REPLACED by a stub that draws a chart.

    So a test on this fixture covers the chart FALLBACK: the chart, prefetch
    queue and cache machinery that only warm_start's first-launch chart (no
    globe on disk) and Chart in Products with no launcher behind the panel
    can reach. It does NOT cover Browse as shipped. In the app a launcher
    owner is always there, and every click goes to the globe and never
    reaches the chart. Browse as shipped, with no _globe_click override, a
    stub owner and a recording web page, is test_mapwin_shipped.py.

    Fresh because almost everything here is about render/cache/queue state, and
    a window carried between tests would make each one depend on the last.
    Construction is cheap; only the owner is not.
    """
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append((cmd, ok, log, err))
    w._paint = lambda page: None            # no real canvas in a test
    # The legacy suite exercises the CHART FALLBACK, not the shipped click.
    # The panel opens on Global and routes EVERY click onto the globe, so
    # this pins the region back and stands the chart road up in the globe's
    # place. A test on this fixture therefore says nothing about what a click
    # does in the app; the globe-first behavior is pinned in
    # test_mapwin_shipped.py (and test_the_panel_opens_on_the_globe below).
    #
    # The stub RENDERS rather than declining, because declining no longer
    # falls through to a chart: a product the globe cannot wear now says so
    # and sends you to the Products page (see MesoPanel._no_globe_form). One
    # seam here keeps the hundred chart assertions below asking the question
    # they were written to ask.
    w.region.setCurrentText("United States")
    # Construction on Global force-unchecked Prefetch (the world-render
    # rule); the regional legacy suite expects it on, as it was when the
    # panel opened regional.
    w.prefetch.setChecked(True)

    def _chart_instead(btn):
        w._user_clicked = True
        w._globe_hold = False
        w._show(btn)
        w._queue_prefetch()
        return True
    w._globe_click = _chart_instead
    return w


def click(w, label):
    for btns in w.buttons.values():
        for b in btns:
            if b.text() == label:
                w._on_param(b)
                return b
    raise AssertionError(f"no parameter button named {label!r}")


def finish(w, title="chart"):
    """Complete the in-flight render with a real (empty) figure."""
    w.calls[-1][1]([Page(plt.figure(), title=title)])


def all_buttons(w):
    return [b for btns in w.buttons.values() for b in btns]


# ---------------------------------------------------------------------------
# Rule 1 -- it is a browser
# ---------------------------------------------------------------------------
def test_the_tabs_are_parameter_categories(win):
    assert [win.tabs.tabText(i) for i in range(win.tabs.count())] == \
        ["Surface", "Upper Air", "Thermodynamics", "Wind Shear",
         "Composite Indices"]


def test_there_is_no_generate_button_and_no_product_dropdown(win):
    """Rule 1. The strip may hold region/sector/model combos — those say WHERE
    and WHEN. Nothing may hold a list of PRODUCTS, and nothing may say
    Generate: a parameter is one click, always."""
    labels = {b.text() for b in win.findChildren(QPushButton)}
    assert not [t for t in labels if "generate" in t.lower()]
    params = {lab for _c, items in fb_mapwin.CATEGORIES for lab, _s, _e in items}
    for combo in win.findChildren(QComboBox):
        entries = {combo.itemText(i) for i in range(combo.count())}
        assert not (entries & params), f"a dropdown holds parameters: {entries}"


def test_every_parameter_is_its_own_button(win):
    n = sum(len(items) for _c, items in fb_mapwin.CATEGORIES) + 1   # +Mideast
    assert len(all_buttons(win)) == n


def test_it_opens_on_the_300mb_jet(win):
    """Where a synoptic look starts."""
    assert win.tabs.tabText(win.tabs.currentIndex()) == "Upper Air"
    assert win._checked().text() == fb_mapwin.DEFAULT_PARAM == "300 mb Wind Speed"


def test_it_lives_in_the_tab_bar(win):
    """It is a TAB, not a button hidden on another tab's toolbar. Since the
    merge it is the Mesoanalysis tab's Browse sub-view, with the launcher
    (the former Regional Maps tab) beside it as Products — whose save-a-PNG
    workflow stays untouched, its parameter wall out of it."""
    w = owner()
    assert "Mesoanalysis" in w._tab_pages
    # The panel lives INSIDE the Mesoanalysis page (under the Browse sub-tab),
    # and the sub-tab strip offers exactly the two merged views.
    assert w._tab_pages["Mesoanalysis"].isAncestorOf(w._meso)
    assert [w.meso_subtabs.tabText(i)
            for i in range(w.meso_subtabs.count())] == ["Global Analysis", "Products"]
    # The launcher page is a sibling view on the same tab, not the panel's
    # host — and no Mesoanalysis buttons leak into it.
    assert w._tab_pages["Mesoanalysis"].isAncestorOf(
        w._tab_pages["Regional Maps"])
    assert not w._tab_pages["Regional Maps"].isAncestorOf(w._meso)
    from PyQt6.QtWidgets import QPushButton as _QPB
    assert not [b for b in w._tab_pages["Regional Maps"].findChildren(_QPB)
                if "Mesoanalysis" in b.text()]


def test_regional_maps_is_no_longer_a_top_level_tab():
    """The merge: one Mesoanalysis tab carries both views, and the old tab
    name still NAVIGATES — _goto_tab("Regional Maps") is the alias every
    reveal closure and polar shortcut still calls, and it must land on the
    Mesoanalysis tab with the Products view frontmost."""
    w = owner()
    names = [w._tab_name(i) for i in range(w.tabs.count())]
    assert "Regional Maps" not in names
    assert "Mesoanalysis" in names
    w.meso_subtabs.setCurrentIndex(0)                   # park on Browse
    w._goto_tab("Regional Maps")
    assert w._tab_name(w.tabs.currentIndex()) == "Mesoanalysis"
    assert w.meso_subtabs.currentWidget() is w._meso_products_page


# ---------------------------------------------------------------------------
# Rule 2 -- opening is free
# ---------------------------------------------------------------------------
def test_opening_the_window_renders_nothing(win):
    """Rule 2. A parameter IS highlighted at open; that must not start work."""
    assert win._checked() is not None
    assert win._active is None
    assert not win._queue
    assert not win.calls


def test_prefetch_starts_only_after_a_click(win):
    win._queue_prefetch()
    assert not win._queue, "prefetch ran before any click"
    click(win, "500 mb Relative Vorticity")
    assert win._queue, "prefetch did not start after a click"


def test_prefetch_can_be_turned_off(win):
    click(win, "500 mb Relative Vorticity")
    assert len(win._queue) > 5
    win.prefetch.setChecked(False)
    assert not win._queue
    # A click still queues ITSELF — that is the user asking, not prefetch.
    # What must not come back is the rest of the category behind it.
    click(win, "500 mb Wind Speed")
    assert [k[2] for k in win._queue] == ["wind500"], \
        "prefetch re-armed itself while switched off"


def test_prefetch_only_covers_the_open_category(win):
    click(win, "500 mb Relative Vorticity")
    queued = {k[2] for k in win._queue} | {win._active[2]}
    upper = {s for lab, s, e in dict(fb_mapwin.CATEGORIES)["Upper Air"]}
    assert queued <= upper, "prefetch reached outside the open tab"


# ---------------------------------------------------------------------------
# Rules 3 and 4 -- the queue
# ---------------------------------------------------------------------------
def test_only_one_render_is_ever_in_flight(win):
    """Rule 3. This is a correctness rule, not a politeness one."""
    click(win, "500 mb Relative Vorticity")
    assert len(win.calls) == 1
    click(win, "300 mb Wind Speed")            # while the first is still running
    click(win, "850 mb Temperature")
    assert len(win.calls) == 1, "a second render started before the first ended"
    finish(win)
    assert len(win.calls) == 2


def test_a_click_jumps_the_prefetch_queue(win):
    """Rule 4."""
    click(win, "500 mb Relative Vorticity")      # running; 22 prefetch jobs behind it
    assert len(win._queue) > 5
    want = click(win, "200 mb Wind Speed")     # clicked while prefetch is stacked up
    assert win._queue[0][2] == want.subcommand, \
        "the clicked parameter is not next in line"
    finish(win)
    assert win._active[2] == want.subcommand


def test_the_queue_drains_in_order(win):
    click(win, "500 mb Relative Vorticity")
    first = win._active[2]
    nxt = win._queue[0][2]
    finish(win)
    assert first != nxt and win._active[2] == nxt


@pytest.mark.parametrize("change", [
    lambda w: w.sector.setCurrentText("Southeast"),
    lambda w: w.roads.setChecked(True),
    lambda w: w.tabs.setCurrentIndex(0),
    lambda w: w.region.setCurrentText("Europe"),
])
def test_changing_what_you_are_looking_at_drops_the_prefetch(change, win):
    """Nothing queued for the OLD context may survive — those jobs are for a
    chart nobody is looking at any more.

    Note this is not "the queue empties". Changing sector re-queues the
    parameter you are standing on under the new sector, and opening a category
    prefetches THAT category; both are the window getting ready for the click
    you are about to make. What must not survive is work aimed at where you
    just were. The render already RUNNING is left alone: it cannot be
    cancelled mid-flight and its result is still worth caching."""
    click(win, "500 mb Relative Vorticity")
    before = set(win._queue)
    assert len(before) > 5
    running = win._active
    change(win)
    assert not (set(win._queue) & before), "stale prefetch survived"
    assert win._active is running


# ---------------------------------------------------------------------------
# Rule 5 -- the cache
# ---------------------------------------------------------------------------
def test_a_drawn_chart_comes_back_instantly(win):
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")
    n = len(win.calls)
    click(win, "500 mb Relative Vorticity")
    assert len(win.calls) == n, "a cached chart was re-rendered"
    assert "cached" in win.status.text()


@pytest.mark.parametrize("change,field", [
    (lambda w: w.sector.setCurrentText("Southeast"), "sector"),
    (lambda w: w.region.setCurrentText("Europe"), "region"),
])
def test_the_cache_key_carries_every_input(change, field, win):
    """Rule 5. Two charts that differ in ANY of these are different charts."""
    before = win.key_for("vort500")
    change(win)
    assert win.key_for("vort500") != before, f"{field} is missing from the key"


def test_the_cache_is_capped_and_closes_what_it_evicts(win):
    """A matplotlib Figure holds a canvas and pyplot keeps its own reference,
    so dropping ours frees nothing — the cap would be a comment, not a budget."""
    figs = []
    for i in range(fb_mapwin.CACHE_MAX + 4):
        f = plt.figure()
        figs.append(f)
        win._store(("k", i), Page(f, title=str(i)))
    assert len(win._cache) == fb_mapwin.CACHE_MAX
    live = set(plt.get_fignums())
    evicted = figs[:4]
    assert not [f for f in evicted if f.number in live], \
        "an evicted figure was dropped but never closed"
    for f in figs[4:]:
        plt.close(f)


def test_the_visible_chart_is_never_closed_underneath_you(win):
    """Eviction must skip whatever is on screen, or a long browse would close
    the canvas the user is currently looking at."""
    win._paint = fb_mapwin.MesoPanel._paint.__get__(win)   # real paint
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")
    on_screen = win._page_widget._fb_page
    for i in range(fb_mapwin.CACHE_MAX + 4):
        win._store(("filler", i), Page(plt.figure(), title=str(i)))
    assert on_screen.fig.number in set(plt.get_fignums())


# ---------------------------------------------------------------------------
# Rule 6 -- the two-engine United States sector list
# ---------------------------------------------------------------------------
GFS_SECTORS = [lab for lab, eng, _ in fb_mapwin.US_SECTORS if eng == "gfs"]
RAP_SECTORS = [lab for lab, eng, _ in fb_mapwin.US_SECTORS if eng == "rap"]


def test_the_us_tab_carries_both_engines():
    assert GFS_SECTORS == ["Hawaii", "Alaska", "Puerto Rico & Caribbean",
                           "United States Overview"]
    assert len(RAP_SECTORS) == 12          # full CONUS + the 11 SPC sectors


@pytest.mark.parametrize("sector", GFS_SECTORS)
def test_rap_only_parameters_grey_out_offshore(sector, win):
    """Rule 6. RAP has no grid over any of these, so the RAP-only CHARTS
    cannot be computed — but a product the GLOBE can build (the 925 suite,
    and since 2026-09-17 the whole severe half of the panel) stays
    clickable with the dual tooltip, and only chart-and-globe incapable
    products grey out. Greyed, never hidden."""
    win.sector.setCurrentText("CONUS")
    assert all(b.isEnabled() for b in all_buttons(win) if b.engine == "rap")
    win.sector.setCurrentText(sector)
    rap = [b for b in all_buttons(win) if b.engine == "rap"]
    assert rap, "test is vacuous"
    import fb_meso_global
    for b in rap:
        if fb_meso_global.supports(b.subcommand):
            assert b.isEnabled() and "GLOBE" in b.toolTip(), b.text()
        else:
            assert not b.isEnabled(), b.text()
    assert not any(b.isHidden() for b in rap), "greyed out, not hidden"
    assert "RAP only" in rap[0].toolTip()


def test_a_disabled_parameter_cannot_stay_selected(win, monkeypatch):
    """A highlighted parameter that the sector cannot serve would not match
    what is on screen, so the panel falls back to the default.

    EVERY product the panel lists is servable on every sector now (the
    globe builds them all -- 2026-09-17), so there is no live product left
    to walk this road with. The RULE still has to hold for the next one,
    so the globe is told it cannot build effective shear and the sector
    change is what has to notice; a gate that only ran on a product nobody
    can name any more is a gate nobody would find broken."""
    import fb_meso_global
    real = fb_meso_global.supports
    monkeypatch.setattr(fb_meso_global, "supports",
                        lambda s: False if s == "eshear" else real(s))
    win.sector.setCurrentText("CONUS")
    win._check_only(next(b for b in all_buttons(win)
                         if b.text() == "Effective Bulk Shear"))
    win.sector.setCurrentText("Hawaii")
    assert win._checked().text() == fb_mapwin.DEFAULT_PARAM
    assert win._checked().isEnabled()


def test_the_severe_parameters_survive_a_sector_change(win):
    """...and the other half of that rule, which is the one that broke: a
    product the new sector CAN serve stays selected. Effective shear used
    to be thrown back to the default on every GFS sector because its
    button greyed out there."""
    win.sector.setCurrentText("CONUS")
    win._check_only(next(b for b in all_buttons(win)
                         if b.text() == "Effective Bulk Shear"))
    win.sector.setCurrentText("Hawaii")
    assert win._checked().text() == "Effective Bulk Shear"


# ---------------------------------------------------------------------------
# The analysis only
# ---------------------------------------------------------------------------
def test_the_panel_asks_no_question_about_time(win):
    """Browse is the analysis. There is no hour and no model anywhere on the
    panel, and every chart it asks for is the analysis engine's."""
    cmd, _ = win.build_command("wind300")
    assert os.path.basename(cmd[0]) == "weather_maps.py"
    assert "--fhr" not in cmd and "--model" not in cmd


def test_the_rail_fits_the_column(win):
    """NOTHING in the rail may ask for more than the column is wide.

    The regression this pins had no error and no traceback. The old Forecast
    tab's time bar was one QHBoxLayout of thirteen controls with a 706px
    minimum; the rail is 300px with no horizontal scrollbar, so showing it
    stretched the rail's inner widget to 710 and every parameter button
    stretched with it. A QPushButton CENTERS its label, so thirty labels moved
    off the right edge at once and the tab came up as a wall of blank rows --
    the navigation gone, with nothing to say it had happened.

    So the assertion is on the WIDTHS, not on the symptom: a block that
    outgrows the column fails here rather than silently blanking the wall."""
    rail_w = fb_mapwin.MesoPanel.RAIL_W
    inner = win._rail.widget()
    assert inner.maximumWidth() <= rail_w, \
        "the rail's inner widget must be capped, or one wide control takes " \
        "the whole column with it"
    for name, block in (("strip", win._strip), ("tabs", win.tabs),
                        ("extras", win._extras), ("log", win._log_box)):
        got = block.minimumSizeHint().width()
        assert got <= rail_w, f"{name} wants {got}px in a {rail_w}px rail"
    assert inner.minimumSizeHint().width() <= rail_w


def test_a_click_queues_its_own_chart_once(win):
    """There is one analysis per parameter: prefetch queues the REST of the
    category, never a second copy of the chart on screen."""
    click(win, "500 mb Relative Vorticity")
    assert [k for k in win._queue if k[2] == "vort500"] == []


def test_the_mideast_extra_shows_only_on_the_mideast(win):
    win.region.setCurrentText("United States")
    assert win._mideast_btn.isHidden()
    win.region.setCurrentText("Middle East")
    assert not win._mideast_btn.isHidden()


# ---------------------------------------------------------------------------
# Dispatch -- the right engine for the right thing
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("sector", GFS_SECTORS)
def test_offshore_sectors_route_to_the_gfs_engine(sector, win):
    win.sector.setCurrentText(sector)
    cmd, why = win.build_command("wind300")
    assert cmd and os.path.basename(cmd[0]) == "us_weather_maps.py", why
    key = dict((lab, k) for lab, _e, k in fb_mapwin.US_SECTORS)[sector]
    assert cmd[cmd.index("--sector") + 1] == key


@pytest.mark.parametrize("sector", RAP_SECTORS)
def test_conus_sectors_stay_on_rap(sector, win):
    win.sector.setCurrentText(sector)
    cmd, _ = win.build_command("wind300")
    assert os.path.basename(cmd[0]) == "weather_maps.py"


@pytest.mark.parametrize("region", list(fb_mapwin.REGIONS))
def test_every_region_resolves_to_a_script_that_exists(region, win):
    win.region.setCurrentText(region)
    cmd, why = win.build_command("wind300")
    assert cmd is not None, f"{region}: {why}"
    assert os.path.exists(cmd[0]), f"{region}: missing {cmd[0]}"


def test_a_parameter_with_no_live_figure_says_so(win):
    click(win, "500 mb Relative Vorticity")
    win.calls[-1][1]([])                 # the hook drew nothing
    assert "doesn't draw its own figure" in win.status.text()


def test_the_outlooks_are_not_on_any_tab(win):
    """They fetch a finished SPC/WPC PNG — no live figure to hand back — so in
    a window whose whole premise is a live figure they would be a button that
    silently does nothing."""
    for b in all_buttons(win):
        assert "Outlook" not in b.text() and "WWA" not in b.text()


# ---------------------------------------------------------------------------
# Rule 7 -- pop out and put back
# ---------------------------------------------------------------------------
def _drawn(panel):
    """Give a panel some state worth losing.

    The cache is cleared first: this panel is the app's real one and is shared
    across the tests below, so a chart another test already drew would be
    served from cache and no render would run at all -- leaving `calls` empty
    and the test measuring nothing."""
    panel._cache.clear()
    panel._queue.clear()
    panel._active = None
    calls = []
    panel._render = lambda cmd, ok, log, err: calls.append((cmd, ok))
    panel._paint = lambda page: None
    # chart-path exercise: the shared panel opens on Global, which routes
    # clicks onto the globe AND forces Prefetch off (the world-render
    # rule) — pin the regional chart context, like the win fixture does.
    # The stub RENDERS rather than declining, because declining no longer
    # falls through to a chart (see the win fixture).
    def _chart_instead(b):
        panel._user_clicked = True
        panel._globe_hold = False
        panel._show(b)
        panel._queue_prefetch()
        return True
    panel._globe_click = _chart_instead
    panel.region.setCurrentText("United States")
    panel.prefetch.setChecked(True)
    for btns in panel.buttons.values():
        for b in btns:
            if b.text() == "500 mb Relative Vorticity":
                panel._on_param(b)
    assert calls, "nothing rendered — the panel served a cached chart"
    calls[-1][1]([Page(plt.figure(), title="500 mb Relative Vorticity")])
    return (len(panel._cache), len(panel._queue), panel._checked().text())


def test_the_popped_out_panel_gets_minimize_and_maximize():
    """Rule 7. A plain Qt.Window gets a close button and nothing else on most
    window managers, which would leave a full-screen chart resizable only by
    dragging a corner and impossible to park on the taskbar."""
    p = owner()._meso
    try:
        p.pop_out()
        assert p.isWindow()
        f = p.windowFlags()
        assert f & Qt.WindowType.WindowMinimizeButtonHint
        assert f & Qt.WindowType.WindowMaximizeButtonHint
        assert f & Qt.WindowType.WindowCloseButtonHint
    finally:
        p.put_back()


def test_the_round_trip_keeps_the_cache_and_the_queue():
    """Rule 7. The panel is reparented, not rebuilt — the twelve charts you
    just drew must still be there when you put it back."""
    w = owner()
    p = w._meso
    before = _drawn(p)
    assert before[0] and before[1], "test is vacuous — nothing was drawn"
    try:
        p.pop_out()
        assert (len(p._cache), len(p._queue), p._checked().text()) == before
        p.put_back()
        assert (len(p._cache), len(p._queue), p._checked().text()) == before
        assert w._tab_pages["Mesoanalysis"].isAncestorOf(p)
    finally:
        if p.popped_out:
            p.put_back()


def test_the_tab_shows_a_placeholder_while_popped_out():
    """An empty tab where the panel used to be reads as a broken tab."""
    w = owner()
    p = w._meso
    try:
        p.pop_out()
        assert p._stub is not None
        assert w._tab_pages["Mesoanalysis"].isAncestorOf(p._stub)
        assert not w._tab_pages["Mesoanalysis"].isAncestorOf(p)
    finally:
        p.put_back()
    assert p._stub is None


def test_closing_the_window_puts_it_back_instead_of_destroying_it():
    """A window close means 'done with the big view', not 'throw away the
    charts I just drew' — the cache and queue live on this widget."""
    w = owner()
    p = w._meso
    before = _drawn(p)
    p.pop_out()
    p.close()
    assert not p.popped_out
    assert w._tab_pages["Mesoanalysis"].isAncestorOf(p)
    assert (len(p._cache), len(p._queue), p._checked().text()) == before


# ---------------------------------------------------------------------------
# The 🗺 landing map -- reachable on demand, never a gate on Pop out
# ---------------------------------------------------------------------------
def test_pop_out_goes_straight_to_the_chart():
    """Pop out must land on the chart, exactly as it always has -- CONUS by
    construction the first time (REGIONS' own first entry), whatever you
    were last viewing every other time, since pop_out()/put_back() reparent
    this same widget rather than rebuilding it. The 🗺 button reaches the
    map on demand; it must never gate getting here."""
    p = owner()._meso
    try:
        p.pop_out()
        assert not p._content.isHidden()
        assert p._landing.isHidden()
    finally:
        p.put_back()


def test_the_map_button_arms_on_the_current_region():
    """Whatever the strip carries is what the landing map arms — the region
    combo's current value, nothing else (Global by construction now)."""
    p = owner()._meso
    p.region.setCurrentText("United States")
    try:
        p._show_landing()
        assert p._landing_panel.map.armed() == "conus"
    finally:
        p._hide_landing()

    p.region.setCurrentText("Europe")
    try:
        p._show_landing()
        assert p._landing_panel.map.armed() == "eu"
    finally:
        p._hide_landing()
        p.region.setCurrentText("Global")              # leave as found


def test_picking_on_the_landing_map_reveals_the_panel_and_sets_the_region():
    p = owner()._meso
    try:
        p._show_landing()
        box = next(f for f in p._landing_panel.map._features if f.key == "atl")
        p._on_landing_picked(box)
        assert p.region.currentText() == "Atlantic"
        assert not p._content.isHidden()
        assert p._landing.isHidden()
    finally:
        p._hide_landing()
        p.region.setCurrentText("Global")              # leave as found


def test_keep_the_current_view_skips_the_landing_map():
    """The armed box is already a valid pick, so this link costs the viewer
    the same one click as changing their mind would — it is not a second,
    lesser path."""
    p = owner()._meso
    before = p.region.currentText()
    try:
        p._show_landing()
        p._skip_landing()
        assert not p._content.isHidden()
        assert p._landing.isHidden()
        assert p.region.currentText() == before     # untouched
    finally:
        p._hide_landing()


def test_closing_while_on_the_landing_map_still_returns_the_panel():
    """A window closed while the 🗺 button's map is up must not leave the tab
    stuck showing the map the next time someone looks at it."""
    p = owner()._meso
    p.pop_out()
    p._show_landing()
    p.close()                              # closeEvent -> put_back()
    assert not p.popped_out
    assert not p._content.isHidden()


def test_changing_the_sector_before_any_click_draws_nothing():
    """A parameter is highlighted from construction, so without a gate the
    saved-state restore at startup would kick off a render nobody asked for."""
    p = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    calls = []
    p._render = lambda *a: calls.append(a)
    p.sector.setCurrentText("Southeast")
    p.region.setCurrentText("Europe")
    assert not calls and p._active is None


# ---------------------------------------------------------------------------
# The opening chart
# ---------------------------------------------------------------------------
# The tab used to open on "Pick a parameter above." -- a correct instruction and
# a useless first screen, since the answer is always the same. It draws itself
# now, kicked off behind the boot window.
def test_warm_start_draws_the_conus_300mb_chart(win):
    win.warm_start()
    assert len(win.calls) == 1
    cmd = win.calls[0][0]
    assert os.path.basename(cmd[0]) == "weather_maps.py"
    assert cmd[1] == "wind300"
    assert "--sector" not in cmd, "the opening chart is full CONUS"
    assert "--fhr" not in cmd, "the opening chart is the analysis"


def test_warm_start_does_not_arm_prefetch(win):
    """It is not a click. Opening the app must not also start pulling the
    other twenty-two Upper Air fields off THREDDS."""
    win.warm_start()
    assert not win._queue, "warm start armed prefetch"
    assert win._user_clicked is False
    # ...and the first real click still does arm it.
    win._active = None
    click(win, "500 mb Relative Vorticity")
    assert win._user_clicked is True and len(win._queue) > 5


def test_warm_start_is_idempotent(win):
    """Called twice, the second finds the chart cached and touches nothing."""
    win.warm_start()
    finish(win, "300 mb Wind Speed")
    n = len(win.calls)
    win.warm_start()
    assert len(win.calls) == n, "a cached opening chart was re-rendered"


def test_warm_start_never_interrupts_a_render_in_flight(win):
    click(win, "500 mb Relative Vorticity")
    n = len(win.calls)
    win.warm_start()
    assert len(win.calls) == n


# ---------------------------------------------------------------------------
# The opening chart lands, or gives up -- but always lands SOMEWHERE
# ---------------------------------------------------------------------------
# prewarm_imagery starts this render and no longer blocks on it: a 90-120 s
# fetch-and-contour spent on the SPLASH SCREEN held the whole application shut
# for one tab, so the wait moved inside the app where the panel's own progress
# bar covers it.
#
# warm_landed() must still distinguish "working" from "gave up" -- every one of
# these is a way an indicator reading it could wait forever if the predicate
# only went true on success.
def test_the_opening_chart_is_not_landed_until_it_lands(win):
    assert win.warm_landed() is False
    win.warm_start()
    assert win.warm_landed() is False, "landed before it had drawn anything"
    finish(win, "300 mb Wind Speed")
    assert win.warm_landed() is True


def test_a_failed_opening_render_still_lands(win):
    """A dead THREDDS must resolve the predicate when the render gives up, so
    an indicator stops waiting instead of spinning forever."""
    win.warm_start()
    win.calls[-1][3]("THREDDS unreachable")      # the error callback
    assert win.warm_landed() is True


def test_a_product_that_draws_nothing_still_lands(win):
    win.warm_start()
    win.calls[-1][1]([])                          # no pages
    assert win.warm_landed() is True


def test_an_already_cached_opening_chart_lands_immediately(win):
    """Nothing is dispatched, so no completion callback ever fires -- the
    predicate has to notice that for itself, or it reports "still drawing"
    for a render that was never started."""
    win._cache[win.key_for("wind300")] = Page(plt.figure(), title="cached")
    win.warm_start()
    assert not win.calls, "a cached chart was re-rendered at boot"
    assert win.warm_landed() is True


# ---------------------------------------------------------------------------
# Fit, and folding the controls away
# ---------------------------------------------------------------------------
def _charted(win):
    """Put a real cartopy chart on the panel so Fit has something to act on."""
    import cartopy.crs as ccrs
    fig = plt.figure(figsize=(9, 5))
    ax = fig.add_subplot(projection=ccrs.PlateCarree())
    ax.set_extent([-125, -66, 23, 50], crs=ccrs.PlateCarree())
    win._paint = fb_mapwin.MesoPanel._paint.__get__(win)
    win._paint(Page(fig, title="t"))
    return ax


def test_fit_is_gray_until_there_is_something_to_undo(win):
    ax = _charted(win)
    assert not win.fit_btn.isEnabled()
    ax.set_xlim(-100, -90)
    win._sync_fit_btn()
    assert win.fit_btn.isEnabled()


def test_fit_restores_the_framing_the_product_drew(win):
    """Not the toolbar's Home: that replays a navigation stack the wheel and
    drag never push onto, so Home after wheeling around does nothing."""
    ax = _charted(win)
    home = (ax.get_xlim(), ax.get_ylim())
    ax.set_xlim(-100, -90)
    ax.set_ylim(35, 40)
    assert win.fit_view() is True
    assert (ax.get_xlim(), ax.get_ylim()) == home
    assert not win.fit_btn.isEnabled()


def test_folding_the_controls_keeps_the_sector_strip(win):
    """Where and when are things you change WHILE reading; hiding them would
    mean unfolding to do it."""
    assert not win.tabs.isHidden()
    win.toggle_controls()
    assert win.tabs.isHidden()
    assert not win.region.isHidden() and not win.sector.isHidden()
    assert "Show" in win.collapse_btn.text()
    win.toggle_controls()
    assert not win.tabs.isHidden()
    assert "Hide" in win.collapse_btn.text()


def test_the_mesoanalysis_tab_is_never_persisted():
    """It is a BROWSER: it opens on the CONUS 300 mb jet every time rather than
    resuming wherever the last session was left.

    This is also the only real cure for the sticky Roads toggle. Saved state
    keys a widget by its layout INDEX, a shipped build wrote a state file with
    Roads and Prefetch swapped, and every later launch restored that swap onto
    whichever widget now holds the slot -- so fixing the ORDER could not fix a
    file already written against the broken one.
    """
    w = owner()
    assert "Mesoanalysis" not in w._UI_STATE_TABS
    assert "Mesoanalysis" not in w._capture_ui_state()


def test_it_opens_in_a_known_state_every_time():
    """GLOBAL, 300 mb winds, roads off -- every launch, no exceptions.
    (Globe-first since 2026-08-29: the planet is what a launch means.)

    Built FRESH rather than read off owner()._meso: that panel is shared across
    this module and earlier tests have clicked around in it, so asserting on it
    would be asserting on their leftovers instead of on what a launch gives you.
    """
    p = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    assert p.region.currentText() == "Global"
    assert p.sector.currentText() == "(whole region)"
    assert p._checked().text() == fb_mapwin.DEFAULT_PARAM == "300 mb Wind Speed"
    assert p.roads.isChecked() is False
    assert p.prefetch.isChecked() is False   # the world-render rule
    # ...and one region pick away, the regional chart contract is intact
    p.region.setCurrentText("United States")
    assert p.sector.currentText() == "CONUS"
    cmd, _why = p.build_command(p._checked().subcommand)
    assert os.path.basename(cmd[0]) == "weather_maps.py"
    assert cmd[1] == "wind300"
    assert "--sector" not in cmd and "--fhr" not in cmd


@pytest.mark.parametrize("region", list(fb_mapwin.REGIONS))
def test_roads_is_off_by_default_everywhere(region, win):
    """Off on every map and every region, and the switch ASKS for them rather
    than suppressing them -- weather_maps.SHOW_ROADS is False now, so an argv
    that says nothing draws no roads."""
    win.region.setCurrentText(region)
    assert win.roads.isChecked() is False
    cmd = win.build_command("wind300")[0]
    assert "--roads" not in cmd
    win.roads.setChecked(True)
    assert "--roads" in win.build_command("wind300")[0]


def test_the_engine_default_is_no_roads():
    """The panel is not the only caller. A bare run of any engine, with no
    flag at all, must draw no roads."""
    import weather_maps as wm
    assert wm.SHOW_ROADS is False


def test_roads_is_part_of_the_cache_key(win):
    """Roads on and roads off are different charts; serving one for the other
    would be a stale image under a correct label."""
    before = win.key_for("wind300")
    win.roads.setChecked(True)
    assert win.key_for("wind300") != before


# ---------------------------------------------------------------------------
# The loading bar
# ---------------------------------------------------------------------------
# Every engine already prints "PROGRESS <frac> <what it is doing>" as it works;
# the launcher's job cards have always read those. Here they were being thrown
# at a text label, so a click looked like a frozen pane for ninety seconds.
def test_the_bar_appears_on_dispatch_not_on_the_first_progress_line(win):
    """The first PROGRESS line can be twenty seconds in -- a model fetch
    happens before there is anything to report -- and an empty pane for those
    twenty seconds is the frozen look the bar exists to remove."""
    assert win.bar.isHidden()
    click(win, "500 mb Relative Vorticity")
    assert not win.bar.isHidden()
    assert win.bar.maximum() == 0, "a determinate bar parked at 0 reads as hung"
    assert "Drawing" in win.status.text()


def test_progress_lines_drive_the_bar(win):
    click(win, "500 mb Relative Vorticity")
    log = win.calls[-1][2]
    log("PROGRESS 0.250 Fetching RAP 300 mb\n")
    assert win.bar.value() == 250
    # The commentary goes to the DETAIL line; the status line keeps the subject.
    assert "Fetching RAP" in win.detail.text()
    log("PROGRESS 0.800 Contouring isotachs\n")
    assert win.bar.value() == 800


def test_the_bar_ignores_everything_that_is_not_progress(win):
    click(win, "500 mb Relative Vorticity")
    log = win.calls[-1][2]
    log("PROGRESS 0.500 halfway\n")
    log("some ordinary line the engine printed\n")
    log("PROGRESS notanumber oops\n")
    assert win.bar.value() == 500, "a non-progress line moved the bar"


@pytest.mark.parametrize("finish_it", [
    lambda w: w.calls[-1][1]([Page(plt.figure(), title="x")]),   # success
    lambda w: w.calls[-1][1]([]),                                # drew nothing
    lambda w: w.calls[-1][3]("boom"),                            # failed
])
def test_every_ending_puts_the_bar_away(finish_it, win):
    click(win, "500 mb Relative Vorticity")
    assert not win.bar.isHidden()
    finish_it(win)
    assert win.bar.isHidden(), "the bar outlived the render"


def test_the_bar_sweeps_until_the_engine_has_something_to_say(win):
    """Busy, then real. Qt reads range (0, 0) as the indeterminate sweep."""
    click(win, "500 mb Relative Vorticity")
    assert win.bar.maximum() == 0
    win.calls[-1][2]("PROGRESS 0.400 Fetching RAP\n")
    assert win.bar.maximum() == 1000 and win.bar.value() == 400


def test_waiting_behind_another_render_keeps_the_bar_alive(win):
    """You cannot cancel a render mid-flight, so a click while one is running
    waits. The bar used to wait at a dead 0 -- progress lines belong to the
    OTHER chart and are dropped -- for the length of a chart you are not even
    looking at."""
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")          # a prefetch job is now running
    running = win._active
    click(win, "500 mb Wind Speed")                # jumps the queue, but must wait
    assert win._active is running, "the running render was not left alone"
    assert not win.bar.isHidden(), "the bar went away while we were waiting"
    assert win.bar.maximum() == 0, "a dead trough for the whole other render"
    assert "Waiting" in win.status.text()
    assert "500 mb Wind Speed" in win.detail.text()


def test_progress_for_a_chart_you_did_not_ask_for_does_not_move_the_bar(win):
    """60% of a prefetch is not 60% of your wait."""
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")
    click(win, "500 mb Wind Speed")
    win.calls[-1][2]("PROGRESS 0.600 Fetching something else\n")
    assert win.bar.maximum() == 0, "someone else's progress took over the bar"


def test_a_cached_chart_shows_no_bar_at_all(win):
    """Instant is instant; a bar that flashes is worse than none."""
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")
    win._active = None
    click(win, "500 mb Relative Vorticity")
    assert win.bar.isHidden()
    assert "cached" in win.status.text()


def test_the_status_line_survives_the_engine_talking(win):
    """Two lines, the way the boot window does it. Putting both on one label
    meant the first PROGRESS line erased the answer to "what am I even waiting
    for" -- ninety seconds of engine commentary with no subject."""
    click(win, "500 mb Relative Vorticity")
    subject = win.status.text()
    assert "500 mb Relative Vorticity" in subject
    win.calls[-1][2]("PROGRESS 0.250 Fetching RAP 300 mb\n")
    assert win.status.text() == subject, "the engine overwrote the subject"
    assert "25%" in win.detail.text() and "Fetching RAP" in win.detail.text()


def test_the_detail_line_names_the_sources_before_the_engine_speaks(win):
    """A long wait should say WHICH model and which box it is waiting on, not
    just spin -- the boot window's detail line, for one chart."""
    win.sector.setCurrentText("Southeast")
    click(win, "300 mb Relative Humidity")
    d = win.detail.text()
    assert "weather_maps.py" in d and "rh300" in d
    assert "sector se" in d


def test_roads_shows_in_the_sources_line_only_when_on(win):
    click(win, "500 mb Relative Vorticity")
    assert "roads" not in win.detail.text()
    win.roads.setChecked(True)
    # Free the worker AFTER the toggle: flipping roads redraws what is on
    # screen, so it takes the worker itself, and the next click would then be
    # WAITING rather than dispatched -- and the detail line of a wait names
    # what you are waiting for, not an argv.
    win._active = None
    click(win, "500 mb Wind Speed")
    assert "roads" in win.detail.text()


def test_the_detail_line_clears_with_the_bar(win):
    click(win, "500 mb Relative Vorticity")
    assert win.detail.text()
    finish(win, "x")
    assert win.detail.text() == ""


def test_the_loader_travels_with_the_panel_into_the_window():
    """One panel, reparented -- so the bar and both lines are in the tab AND in
    the popped-out window without a second copy of any of it."""
    w = owner()
    p = w._meso
    try:
        p.pop_out()
        assert p.bar.window() is p and p.detail.window() is p
    finally:
        p.put_back()
    assert p.bar.window() is w and p.detail.window() is w


# ---------------------------------------------------------------------------
# Boxology switch (thickness-only overlay -- see fb_boxology, docs/theory ch.21)
# ---------------------------------------------------------------------------

def test_boxology_rides_only_on_the_thickness_argv(win):
    """Every script this panel drives ACCEPTS --boxology, so a blind append
    would run without error and be silently wrong -- twenty-nine argvs
    carrying a flag only the thickness pipeline reads."""
    win.boxology.setChecked(True)
    thk, _ = win.build_command("thickness")
    cape, _ = win.build_command("sbcape")
    assert "--boxology" in thk
    assert "--boxology" not in cape


def test_boxology_off_sends_no_flag_at_all(win):
    win.boxology.setChecked(False)
    thk, _ = win.build_command("thickness")
    assert "--boxology" not in thk


def test_boxology_is_in_the_cache_key_for_thickness(win):
    """Rule 5 again: the same parameter with the overlay on is a DIFFERENT
    chart, and a key that forgot it would serve the un-shaded image back."""
    before = win.key_for("thickness")
    win.boxology.setChecked(True)
    assert win.key_for("thickness") != before


def test_boxology_does_not_invalidate_every_other_parameter(win):
    """The reason the key entry is SCOPED. Keyed globally it would be honest
    and wasteful: toggling the switch would miss the cache on all thirty
    parameters and refetch each one from the model."""
    before = win.key_for("sbcape")
    win.boxology.setChecked(True)
    assert win.key_for("sbcape") == before


# ---------------------------------------------------------------------------
# Temperature stamps (temperature-fill products only -- see fb_temp_stamps)
#
# A "Temps" checkbox on the rail gated these until 2026-09-19. It was ON by
# default, the globe never drew stamps, and once the broadcast Save went the
# switch reached nothing in the app -- Evan: "drop the Temps switch from the
# rail." What it opened on is what the argv carries now.
# ---------------------------------------------------------------------------

def test_the_stamps_ride_only_on_the_temperature_argvs(win):
    """Same trap as Boxology: every script accepts --temp-stamps, so a blind
    append runs without error and is silently wrong. Four products fill with a
    temperature -- the surface analysis and 850/700/500 -- and the flag stays
    off the other twenty-six argvs."""
    for sub in ("mslp", "temp850", "temp700", "temp500"):
        argv, _ = win.build_command(sub)
        assert "--temp-stamps" in argv, sub
    for sub in ("sbcape", "rh850", "wind300", "thickness"):
        argv, _ = win.build_command(sub)
        assert "--temp-stamps" not in argv, sub


def test_the_rail_carries_no_temps_switch(win):
    """Gone from the widget tree, not just hidden -- a hidden switch is one
    a saved picker state can still restore."""
    assert not hasattr(win, "temp_stamps")
    assert not any(cb.text() == "Temps" for cb in win.findChildren(QCheckBox))


def test_the_stamps_are_no_longer_in_the_cache_key(win):
    """Stamped and un-stamped WERE two different charts, so the switch had to
    be in the key. Nothing can change them now, so a member for them would
    be a constant -- and the members are read positionally."""
    key = win.key_for("temp850")
    assert len(key) == 5, key
    assert key == win.key_for("temp850")


def test_boxology_still_owns_its_own_key_member(win):
    """The two scoped switches shared this tuple. With Temps' member gone,
    Boxology's must still be the LAST one and still scoped to thickness."""
    before = win.key_for("thickness")
    win.boxology.setChecked(True)
    assert win.key_for("thickness") != before
    thk, _ = win.build_command("thickness")
    mslp, _ = win.build_command("mslp")
    assert "--boxology" in thk and "--temp-stamps" not in thk
    assert "--temp-stamps" in mslp and "--boxology" not in mslp


def test_the_key_keeps_its_positional_members_in_place(win):
    """_pump and _label_for_key read this tuple POSITIONALLY -- the sector at
    1, the subcommand at 2 -- so a new member has to go on the end, or every
    queued chart renders and labels itself as something else."""
    key = win.key_for("thickness")
    assert key[1] == win.sector.currentText() and key[2] == "thickness"
    assert win._label_for_key(key) == f"thickness analysis ({key[1]})"


# ---------------------------------------------------------------------------
# Engine-log subrow
# ---------------------------------------------------------------------------

STREAM = ("Fetching RAP isobaric data for 50000 Pa...\n"
          "PROGRESS 0.40 blending the nest\n"
          "Blended NAM 3 km/RAP (82% of frame at full tier).\n")


def test_the_log_takes_narration_and_the_bar_takes_progress(win):
    """Two streams down one pipe. PROGRESS drives the bar and the detail label
    as it always has; everything else is narration that used to be dropped and
    now has somewhere to land."""
    win._want = win._active = win.key_for("vort500")
    win._on_log(STREAM)
    body = win.log.toPlainText().splitlines()
    assert "Fetching RAP isobaric data for 50000 Pa..." in body
    assert "Blended NAM 3 km/RAP (82% of frame at full tier)." in body
    assert not any(l.startswith("PROGRESS") for l in body), \
        "the machine stream leaked into the human one"
    assert "40%" in win.detail.text()
    assert win.bar.value() == 400


def test_the_log_starts_shut_with_the_newest_line_on_the_header(win):
    """The tab is here to show a chart. Seven rows of log open by default is
    the thing you did not come to read -- but 'is it still alive' is what the
    terminal was being consulted for, so the tail answers that for free."""
    assert win.log.isHidden()
    win._want = win._active = win.key_for("vort500")
    win._on_log(STREAM)
    assert "82% of frame" in win.log_tail.text()


def test_toggling_the_log_can_shut_it_again(win):
    """isVisible() is False for anything whose ancestor is not showing, so
    asking it here made `not isVisible()` always True and the button could
    only ever open the pane. Same trap _queue_prefetch documents."""
    assert win.log.isHidden()
    win._toggle_log()
    assert not win.log.isHidden()
    win._toggle_log()
    assert win.log.isHidden(), "the pane would not shut"


def test_the_header_keeps_its_width_when_the_pane_opens(win):
    """The tail is the only stretching item in the header row, so hiding it
    hands its space back and the button slides to the middle -- the header
    appearing to move every time you click it."""
    win._want = win._active = win.key_for("vort500")
    win._on_log(STREAM)
    assert win.log_tail.text()
    win._toggle_log()
    assert win.log_tail.text() == "", "tail should empty, not vanish"
    assert not win.log_tail.isHidden(), "tail must keep holding its slot"


def test_the_log_is_bounded(win):
    """A window onto a stream, not an archive of it: a long session fetching
    twenty products would otherwise hold every line any engine ever printed."""
    for i in range(fb_mapwin.LOG_MAX_LINES + 120):
        win._log_write(f"line {i}")
    lines = win.log.toPlainText().splitlines()
    assert len(lines) <= fb_mapwin.LOG_MAX_LINES
    assert lines[-1] == f"line {fb_mapwin.LOG_MAX_LINES + 119}", \
        "the cap must drop the OLDEST line, not the newest"


# ---------------------------------------------------------------------------
# The 🗺 world picker
# ---------------------------------------------------------------------------
def test_every_world_picker_key_routes_to_a_real_region(win):
    """A stale or misspelled entry in _WORLD_KEY_TO_REGION would silently do
    nothing when clicked -- setCurrentText on a combo with no matching item is
    a no-op, not an error."""
    for key, label in fb_mapwin._WORLD_KEY_TO_REGION.items():
        assert win.region.findText(label) >= 0, f"{key} -> {label!r}"


def test_every_world_picker_box_has_a_route(win):
    """The inverse: every box fb_pickmap_data offers must have somewhere to
    land here, or picking it silently does nothing."""
    import fb_pickmap_data as D
    for key, _label, _box, _tip, _disc in D.REGIONS:
        assert key in fb_mapwin._WORLD_KEY_TO_REGION, key


def test_picking_a_region_on_the_map_aims_the_combo(win):
    win._apply_region_pick("eu")
    assert win.region.currentText() == "Europe"


def test_arctic_and_antarctica_carry_no_disc_on_this_picker(win):
    """Mesoanalysis draws no round whole-hemisphere overview -- that product
    lives on Regional Maps, nested under fb_pickmap_data.REGIONS' arctic/
    antarctica rows (region_discs()). This picker offers boxes only, so
    Arctic/Antarctica's polar sectors are reached the ordinary way: pick the
    region, then the Sector combo _sync_region fills in."""
    win._apply_region_pick("arctic")
    assert win.region.currentText() == "Arctic"
    assert [win.sector.itemText(i) for i in range(win.sector.count())] == \
        ["GR", "GS", "BK", "LP", "CH", "BF", "CA"]

    win._apply_region_pick("antarctica")
    assert win.region.currentText() == "Antarctica"
    assert [win.sector.itemText(i) for i in range(win.sector.count())] == \
        ["AP", "WD", "DML", "EA", "WL", "RS", "MB"]


# ---------------------------------------------------------------------------
# The Global region -- GFS base with the local models blended in where they reach
# ---------------------------------------------------------------------------
def test_global_is_last_so_the_panel_still_opens_on_conus():
    """The first REGIONS entry is what the default resolves to, and a world
    frame is a heavy fetch to make anyone wait for just to reach the tab."""
    assert list(fb_mapwin.REGIONS)[-1] == "Global"
    assert list(fb_mapwin.REGIONS)[0] == "United States"


def test_global_has_no_sector_to_choose(win):
    """One fixed sector is not a decision, so the combo goes quiet rather than
    offering a one-item menu."""
    win.region.setCurrentText("Global")
    assert not win.sector.isEnabled()
    assert [win.sector.itemText(i) for i in range(win.sector.count())] == \
        ["(whole region)"]


def test_global_routes_to_the_gfs_adapters_global_sector(win):
    """us_weather_maps.py IS the GFS adapter; its 'global' sector unclamps the
    fetch box. The value comes from the table, not the combo -- the combo is
    showing '(whole region)' precisely because there was nothing to choose."""
    win.region.setCurrentText("Global")
    cmd, err = win.build_command("wind300")
    assert err is None
    assert os.path.basename(cmd[0]) == "us_weather_maps.py"
    assert cmd[cmd.index("--sector") + 1] == "global"


def test_the_rap_only_parameters_grey_out_on_global(win):
    """Global is GFS, so the RAP-only CHARTS cannot be computed there — but
    a RAP-tagged product whose GLOBE form exists stays clickable, with the
    tooltip naming which half is gated. Only a product neither engine nor
    globe can serve greys out — and it greys, never hides (Rule 6)."""
    win.region.setCurrentText("Global")
    rap = [b for b in all_buttons(win) if b.engine == "rap"]
    assert rap, "test is vacuous"
    import fb_meso_global
    for b in rap:
        if fb_meso_global.supports(b.subcommand):
            assert b.isEnabled(), f"{b.text()} is globe-capable but greyed"
            assert "GLOBE" in b.toolTip()
        else:
            assert not b.isEnabled(), f"{b.text()} has no path but is live"
    assert not any(b.isHidden() for b in rap), "greyed out, not hidden"


@pytest.mark.parametrize("tab", ["Wind Shear", "Thermodynamics"])
@pytest.mark.parametrize("region", ["Global", "Atlantic"])
def test_the_severe_tabs_are_live_everywhere(tab, region, win):
    """THE BUG THIS PINS (2026-09-17). Every parameter on both severe tabs
    was greyed out on every GFS sector -- the whole Wind Shear tab, dead,
    on the region the app opens in. Nothing about the data said so: the
    gate is a CHART gate (only weather_maps.py wires the shear ladder, so
    a GFS sector has no PNG to make), and Browse's click lands on the
    globe, which builds all of it off the GFS isobaric stack.

    So: on a GFS region, every button on these two tabs is clickable, and
    each one's tooltip says which half is gated rather than leaving the
    reader to guess the data is missing."""
    win.region.setCurrentText(region)
    rows = dict(fb_mapwin.CATEGORIES)[tab]
    subs = {s for _lab, s, _e in rows}
    assert len(subs) >= 14, f"{tab} lost its SPC parameters"
    live = [b for b in all_buttons(win) if b.subcommand in subs]
    assert len(live) == len(subs), "a parameter has no button"
    for b in live:
        assert b.isEnabled(), f"{b.text()} is greyed on {region}"
        if b.engine == "rap":
            assert "GLOBE" in b.toolTip(), b.text()


def test_global_is_a_badge_on_the_landing_map_not_a_box():
    """The whole planet has no outline to point at, and every box on the map
    is inside it."""
    p = owner()._meso
    p._show_landing()
    try:
        badge = next(f for f in p._landing_panel.map._features
                     if f.key == "global")
        assert badge.kind == "badge"
        p._on_landing_picked(badge)
        assert p.region.currentText() == "Global"
    finally:
        p._hide_landing()
        p.region.setCurrentText("United States")


def test_prefetch_is_forced_off_on_the_global_frame(win):
    """Rule 4's other edge. Prefetch sweeps the WHOLE category in the
    background -- twenty small fetches on a regional sector, but twenty WORLD
    renders on the global frame, each measured in minutes. That is hours of
    fetching for charts nobody asked for, sitting on a queue a user click then
    has to jump."""
    click(win, "500 mb Relative Vorticity")
    assert len(win._queue) > 5, "test is vacuous — nothing was queued"
    win.region.setCurrentText(fb_mapwin.GLOBAL_REGION)
    assert not win.prefetch.isChecked()
    assert not win.prefetch.isEnabled()
    assert len(win._queue) <= 1, f"global still queued {len(win._queue)} jobs"
    assert "global" in win.prefetch.toolTip().lower(), \
        "a control that goes grey must say why"


def test_prefetch_comes_back_when_you_leave_the_global_frame(win):
    win.region.setCurrentText(fb_mapwin.GLOBAL_REGION)
    assert not win.prefetch.isEnabled()
    win.region.setCurrentText("United States")
    assert win.prefetch.isEnabled()


# ---------------------------------------------------------------------------
# The stitch: this suite's products as data, and the ONE engine they share
# ---------------------------------------------------------------------------
def test_the_stitch_reads_its_level_off_the_parameter(win):
    """Every upper-air parameter already ends in its level, so the subcommand
    IS the mapping -- a second table could be added to without it."""
    for label, want in (("300 mb Wind Speed", 30000), ("200 mb Wind Speed", 20000),
                        ("850 mb Temperature", 85000), ("925 mb Relative Humidity", 92500)):
        click(win, label)
        assert win._globe_level_pa() == want, label


def test_a_parameter_with_no_level_refuses_rather_than_guessing(win):
    """A product with no globe form must SAY so instead of spawning a
    worker to fail minutes later.

    The list of such products has been shrinking since the globe learned
    each family in turn -- MSLP, then CAPE, then the composites, and on
    2026-09-17 the shear ladder and the rest of SPC's two pages. What is
    left is the Mideast dust chart: a RAP gust-and-dryness gate with no
    field to put on the wire."""
    # Highlighted directly: a click on a no-globe product leaves the
    # highlight where it was (MesoPanel._on_param).
    win._check_only(win._mideast_btn)
    assert win._globe_level_pa() is None
    win._active = None
    win._globe_busy = False
    win._build_global()
    assert not win._globe_busy, "dust started a build"
    assert "globe form" in win.status.text().lower()


def test_a_shear_parameter_no_longer_refuses_the_globe(win):
    """The other side of it, and the bug that made the Wind Shear tab
    useless: a bulk-shear product has no isobaric LEVEL, which is not the
    same thing as having no globe form. It builds."""
    win._check_only(next(b for b in all_buttons(win)
                         if b.text() == "Sfc-6 km Bulk Shear"))
    assert win._globe_level_pa() is None, "shear is not a level product"
    win._active = None
    win._globe_busy = False
    win._build_global()
    assert win._globe_busy, "the shear ladder still refuses the globe"
    win._globe_busy = False


def test_the_globe_will_not_start_while_a_chart_is_rendering(win):
    """Rule 3. The adapters re-point weather_maps by mutating its module
    globals, so a blend running beside a chart render would stomp EXTENT and
    the fetchers and both would come out wrong, silently."""
    click(win, "500 mb Relative Vorticity")
    assert win._active is not None, "test is vacuous"
    win._build_global()
    assert not getattr(win, "_globe_busy", False), "the build jumped the engine"
    assert "rendering" in win.status.text().lower()


def test_the_queue_is_HELD_while_the_globe_runs_not_dropped(win):
    """The other direction of the same rule. Held, because dropping would make
    a stitch build silently cancel the browsing you had queued up."""
    click(win, "500 mb Relative Vorticity")
    finish(win, "500 mb Relative Vorticity")
    win._active = None
    queued, started = len(win._queue), len(win.calls)
    assert queued, "test is vacuous — nothing queued"

    win._globe_busy = True
    win._pump()
    assert len(win._queue) == queued, "the queue was drained while globe-busy"
    assert len(win.calls) == started, "a render started while globe-busy"

    win._globe_busy = False
    win._pump()
    assert len(win.calls) == started + 1, "the queue did not resume"
    assert len(win._queue) == queued - 1


def test_two_globe_builds_cannot_overlap(win):
    """A second ask is refused while one blend holds the engine, and the line
    says what is happening. NOT a warning: nothing is wrong here, and a ⚠ next
    to a globe that is drawing perfectly well reads as a failure -- which is
    exactly how a first launch looked, a warning triangle sitting over a map
    that was fine."""
    started = []
    win._owner._mapwin_global = lambda *a, **k: started.append(a)
    try:
        click(win, "300 mb Wind Speed")
        win._active = None
        win._globe_busy = True
        win._build_global()
        assert not started, "a second blend started over a running one"
        text = win.status.text()
        assert "building" in text.lower() and "waits" in text.lower(), text
        assert "\u26a0" not in text, "a refusal that is not a problem wore a ⚠"
    finally:
        win._globe_busy = False
        if hasattr(win._owner, "_mapwin_global"):
            del win._owner._mapwin_global


def test_the_stitch_is_built_from_THIS_SUITES_products():
    """The regression this pins: the button used to build ONE global GFS
    field and call it the map. That replaces every regional product with the
    single model that happens to cover everything -- CONUS stops being RAP
    with the NAM 3 km nest, Europe stops being ICON-EU. The map has to be
    made of the products FrostByte actually draws."""
    labels = [j[0] for j in fb_mapwin.stitch_jobs()]
    assert "CONUS" in labels and "Europe" in labels and "Atlantic" in labels
    assert len(labels) >= 8, labels
    # ...and NOT a single global field standing in for them.
    assert "Global" not in labels


def test_conus_stitches_on_the_native_engine():
    """CONUS is weather_maps itself -- RAP with the NAM 3 km nest -- not an
    adapter over it."""
    conus = dict((j[0], j) for j in fb_mapwin.stitch_jobs())["CONUS"]
    assert conus[1] == "weather_maps"
    assert conus[2] is None, "CONUS takes no --domain"


def test_every_stitch_job_names_a_real_engine_with_a_main():
    """A typo here is a tile that silently never appears on the map. The
    engine's own main() is what gets run, so main() is the contract -- and a
    --domain job has to name an engine whose main actually accepts one."""
    import importlib
    for label, modname, domain in fb_mapwin.stitch_jobs():
        mod = importlib.import_module(modname)
        assert callable(getattr(mod, "main", None)), \
            f"{label}: {modname} has no main()"
        if domain:
            assert "--domain" in open(mod.__file__, encoding="utf-8").read(), \
                f"{label}: {modname} takes no --domain"


def test_the_domain_engines_expand_to_one_tile_each():
    """Each domain is its own product over its own box. Stitching only the
    default would leave the rest of the Arctic bare on a map that has seven
    products covering it."""
    jobs = fb_mapwin.stitch_jobs()
    arctic = [j for j in jobs if j[0].startswith("Arctic")]
    assert len(arctic) == 7, arctic
    assert all(j[2] for j in arctic), "an Arctic tile lost its domain"
    assert len(jobs) == 29, len(jobs)


def test_the_stitch_regions_are_unique():
    labels = [j[0] for j in fb_mapwin.stitch_jobs()]
    assert len(set(labels)) == len(labels), "two tiles share a name"
    mods = [r[1] for r in fb_mapwin.STITCH_REGIONS]
    assert len(set(mods)) == len(mods), mods


def test_last_reopens_the_newest_build_without_building(win, tmp_path,
                                                        monkeypatch):
    """A build takes minutes and the view is ordinary enough to click away
    from. 🧵 Last is the way back: a file open into the embedded pane, not
    a rebuild — so it must not touch the engine guards a build needs."""
    f = tmp_path / "stitched_300mb.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: _StubWeb(),
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_newest", lambda: str(f),
                        raising=False)
    win._reopen_globe()
    assert win.stack.currentWidget() is win._globe_pane, \
        "🧵 Last did not bring the globe up in the panel"
    assert not getattr(win, "_globe_busy", False), "a file open went busy"
    assert not win.calls, "a file open started a render"
    assert "stitched_300mb" in win.status.text()


def test_last_with_nothing_on_disk_says_so(win, monkeypatch):
    """No modal, no build: the status line names 🌐 Refresh as the way to
    get one, the same register every other soft miss in this panel uses."""
    monkeypatch.setattr(owner(), "_mapwin_globe_newest", lambda: None,
                        raising=False)
    win._reopen_globe()
    assert "Refresh" in win.status.text()
    assert not win.calls


def test_the_stitch_option_is_gone_but_its_machinery_is_not():
    """🌐 Refresh (🌐 Global until 2026-09-17) replaced the 🧵 Stitch
    OPTION (2026-08-29): one button
    builds the globe. The stitch machinery deliberately survives
    un-buttoned — stitch_jobs, the launcher's _mapwin_globe, and 🧵 Last
    opening old stitched builds — so a future deep-analysis entry point
    re-exposes it without a rewrite, and months of regional-capture work
    stay tested rather than deleted."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    assert not hasattr(w, "globe_btn"), "the stitch button came back"
    assert not hasattr(w, "_build_globe"), "a second builder reappeared"
    assert hasattr(w, "globe_world_btn") and hasattr(w, "globe_last_btn")
    assert callable(getattr(fb_mapwin, "stitch_jobs"))
    assert callable(getattr(owner(), "_mapwin_globe", None)), \
        "the stitch builder was deleted, not retired"


class _StubWeb(QWidget):
    """Stands in for the QWebEngineView the owner would supply: same two
    calls show_globe makes, none of the web-process cost."""

    def __init__(self):
        super().__init__()
        self.urls, self.reloads = [], 0

    def setUrl(self, url):
        self.urls.append(url.toLocalFile())

    def reload(self):
        self.reloads += 1


def test_the_globe_is_the_panels_main_view(win, tmp_path, monkeypatch):
    """The panel lands on a globe off disk — the main view — and the same
    file shown again reloads rather than being ignored, because a rebuild
    overwrites its own path."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    web = _StubWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_newest",
                        lambda: str(f), raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: None, raising=False)
    win.land_on_globe()
    assert win.stack.currentWidget() is win._globe_pane
    assert web.urls == [str(f)]
    win.land_on_globe()                      # idempotent
    assert web.urls == [str(f)] and web.reloads == 0
    assert win.show_globe(str(f))            # same path again -> fresh field
    assert web.reloads == 1


def test_background_paints_never_steal_the_globe(win, tmp_path, monkeypatch):
    """Warm chart, prefetch, queued fan frames — anything that lands while
    the globe holds the stack paints UNDERNEATH it. Only a fresh deliberate
    chart ask (a parameter click) clears the hold. Regression: the first
    cut keyed this on _user_clicked, which arms once per SESSION — after
    your first click of the day, every prefetch landing could shove the
    globe aside, which is exactly how it bit while changing products."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: _StubWeb(),
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_newest",
                        lambda: str(f), raising=False)
    real_paint = fb_mapwin.MesoPanel._paint

    win._user_clicked = True            # a click happened earlier today
    win.land_on_globe()
    real_paint(win, Page(plt.figure(), title="prefetch"))
    assert win.stack.currentWidget() is win._globe_pane, \
        "a background paint stole the main view"

    click(win, "300 mb Wind Speed")            # a fresh deliberate ask
    real_paint(win, Page(plt.figure(), title="clicked"))
    assert win.stack.currentWidget() is win._page_widget, \
        "a person's click no longer swaps the chart in"

    win.show_globe(str(f))              # 🧵 Last brings the globe back...
    real_paint(win, Page(plt.figure(), title="queued leftover"))
    assert win.stack.currentWidget() is win._globe_pane, \
        "...and the still-draining queue stole it again"


def test_the_panel_opens_on_the_globe(tmp_path, monkeypatch):
    """Globe-first: the region defaults to Global, a click on a supported
    product shows its newest built page instantly (no render), and 🗺 Chart
    in Products is what MAKES the PlateCarree chart now — on the Products
    page, never over the globe."""
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: _StubWeb(),
                        raising=False)
    f = tmp_path / "global_vort500.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda s: str(f) if s == "vort500" else None,
                        raising=False)
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append(cmd)
    w._paint = lambda page: None
    assert w._region() == "Global", "the region no longer defaults to Global"

    for btns in w.buttons.values():
        for b in btns:
            if b.text() == "500 mb Relative Vorticity":
                w._on_param(b)
    assert not w.calls, "an analysis click still rendered a chart"
    assert w.stack.currentWidget() is w._globe_pane, \
        "the click did not land on the globe"

    # 🗺 Chart in Products hands off; it does not draw over the earth.
    armed = []
    setattr(owner(), "_mapwin_in_products",
            lambda *a, **k: (armed.append(a) or (True, "armed")))
    w._chart_in_products()
    assert armed, "🗺 Chart in Products did not arm the Products page"
    assert armed[0][0] == "vort500", "it armed the wrong product"
    assert not w.calls, "the chart was drawn in Browse instead of Products"
    assert w.stack.currentWidget() is w._globe_pane, \
        "the handoff took the globe off the pane"
    delattr(owner(), "_mapwin_in_products")


def test_browse_is_the_analysis_only():
    """Evan, 2026-09-16: "get rid of the forecast stuff in the mesoanalysis
    tab, it takes too long to work" -- "specifically the page you see in the
    image, the forecast stuff under the products tab works fine". No Analysis
    / Forecast tabs, no F-hr, no model menu, no forecast bar with its player
    and 🎞 Save loop: every forecast hour here was a globe built on demand,
    and the Products view's model page has its hours made before anyone
    asks."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    for name in ("modes", "fhr", "model", "fcst_box", "time_row", "scrub",
                 "loop_play", "loop_save", "model_rows", "when"):
        assert not hasattr(w, name), f"the Browse view grew {name} back"
    for name in ("MODE_FORECAST", "FCST_MODELS", "SCRUB_HOURS",
                 "GLOBE_MODELS", "blend_base_for"):
        assert not hasattr(fb_mapwin, name), f"fb_mapwin.{name} is back"
    rail = w._rail.widget()
    tabs = [bar.tabText(i) for bar in rail.findChildren(QTabBar)
            for i in range(bar.count())]
    assert "Forecast" not in tabs, tabs
    labels = [lab.text() for lab in rail.findChildren(QLabel)]
    assert "Model" not in labels and not [t for t in labels
                                          if "Forecast" in t], labels


def test_chart_in_products_never_draws_over_the_globe():
    """The button hands off; it does not render, and it does not press
    Generate on the far side either -- spending a render is the launcher's
    own decision."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append(cmd)
    w._paint = lambda page: None
    for btns in w.buttons.values():
        for b in btns:
            if b.text() == "925 mb Relative Humidity":
                w._check_only(b)
    armed = []
    setattr(owner(), "_mapwin_in_products",
            lambda *a, **k: (armed.append(a) or (True, "armed")))
    try:
        w._chart_in_products()
    finally:
        delattr(owner(), "_mapwin_in_products")
    assert armed, "nothing was armed on the Products page"
    assert armed[0] == ("rh925", "Global", None), \
        "the handoff is the product and where it is -- no hour, no model"
    assert not w.calls, "the chart was drawn in Browse instead of Products"


def test_chart_in_products_hands_over_the_boxology_switch():
    """Evan, 2026-09-16: "make chart in products carry it". The panel sends
    its Boxology state with every handoff; the launcher decides it only
    matters on thickness (test_meso_products_layout pins that half)."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w._render = lambda cmd, ok, log, err: None
    w._paint = lambda page: None
    for btns in w.buttons.values():
        for b in btns:
            if b.subcommand == "thickness":
                w._check_only(b)
    assert w._checked() is not None and w._checked().subcommand == "thickness"
    got = []
    setattr(owner(), "_mapwin_in_products",
            lambda *a, **k: (got.append(k) or (True, "armed")))
    try:
        w.boxology.setChecked(True)
        w._chart_in_products()
        w.boxology.setChecked(False)
        w._chart_in_products()
    finally:
        delattr(owner(), "_mapwin_in_products")
    assert [k.get("boxology") for k in got] == [True, False], got


def test_a_product_with_no_globe_form_says_so_instead_of_going_flat():
    """A product with no globe form used to fall through to a chart over
    the earth; now it names the Products page, which is where a chart is
    made. The Mideast dust gate is what is left of that family -- the
    shear ladder stood here until the globe learned to build it."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append(cmd)
    w._paint = lambda page: None
    w.region.setCurrentText("Middle East")
    w._on_param(w._mideast_btn)
    assert not w.calls, "a no-globe product still drew a chart in Browse"
    assert "Products" in w.status.text(), \
        f"the status line did not say where it is made: {w.status.text()!r}"


def test_a_where_change_moves_the_globe_that_is_already_on_screen():
    """The panel lands on a globe at boot without anyone clicking it, so the
    region combo has to work against THAT — a control that does nothing until
    you click a parameter you can already see highlighted is broken. The gate
    still shuts out a startup restore: nothing moves these combos on its
    own."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append(cmd)
    w._paint = lambda page: None
    aimed = []
    w._globe_click = lambda b: (aimed.append(b.text()) or True)

    # Untouched, no globe landed: a region change starts nothing.
    w.region.setCurrentText("Europe")
    assert not aimed and not w.calls, "an idle panel started work on its own"

    # A globe on screen, and the same kind of change moves it.
    w._globe_hold = True
    w.region.setCurrentText("Atlantic")
    assert aimed == [fb_mapwin.DEFAULT_PARAM]
    assert not w.calls, "it drew a chart instead of moving the globe"


def test_a_globe_capable_product_stays_clickable_on_gfs_sectors():
    """The RAP-only gate is a CHART fact; with the globe able to build the
    product, the button stays enabled and the tooltip says which half is
    gated (a 925 wind on the Global region, for instance).

    Since 2026-09-17 that covers the bulk-shear ladder as well -- it was
    the one family the globe could not build, which is why the whole Wind
    Shear tab greyed out here, and the globe builds it now."""
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    assert w._region() == "Global"
    seen = 0
    for btns in w.buttons.values():
        for b in btns:
            if b.text() in ("925 mb Wind Speed", "Sfc-6 km Bulk Shear", "0-1 km Storm-Relative Helicity"):
                seen += 1
                assert b.isEnabled(), f"{b.text()} is globe-capable but grey"
                assert "GLOBE" in b.toolTip()
    assert seen == 3, "the panel lost one of the products this pins"


def test_the_globe_first_boot_skips_the_warm_world_chart(tmp_path,
                                                         monkeypatch):
    """With Global as the region and a built globe on disk, warm_start must
    NOT queue a full global PlateCarree render behind the landing — that
    held the engine for minutes against the first real ask."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(owner(), "_mapwin_globe_newest", lambda: str(f),
                        raising=False)
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append(cmd)
    w.warm_start()
    assert not w.calls, "the warm chart rendered behind the globe landing"
    assert w.warm_landed()


def test_a_first_launch_draws_the_chart_when_no_globe_exists(monkeypatch):
    """THE FIRST-LAUNCH BLANK PANE. Evan, on a fresh 0.4.0 install: "this
    stuff should be loaded when the splash screen finishes."

    With Global selected and NO built globe anywhere -- which is every first
    launch, since a fresh install's output tree has no globe/ folder at all --
    warm_start returned deferring to the globe and land_on_globe found nothing
    to open. Neither half fell back to the other, so nothing drew and the
    splash closed onto a static label over an empty pane for the several
    minutes the first blend takes. When there is no page to defer TO, the
    chart is what there is."""
    monkeypatch.setattr(owner(), "_mapwin_globe_newest", lambda: None,
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: None, raising=False)
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.region.setCurrentText("Global")
    assert not w._have_globe_page()
    drew = []
    w._show = lambda btn: drew.append(getattr(btn, "subcommand", "?"))
    w.warm_start()
    assert drew, "nothing drew: the splash would close on an empty pane"


def test_the_globe_build_narrates_into_the_engine_log(win, monkeypatch):
    """The Engine log sat empty through the ONE operation long enough to want
    watching. fb_meso_global says what it is doing through `logging` -- each
    field, inset and jet-core count as it lands -- and all of it went to the
    terminal FrostByte was launched from and nowhere else, so a build that was
    working looked exactly like a build that had hung."""
    seen = []
    monkeypatch.setattr(win, "_log_write", lambda line: seen.append(line))

    captured = {}

    def fake_build(sub, done, progress=None, log=None):
        captured["log"] = log
        captured["progress"] = progress

    win._owner._mapwin_global = fake_build
    try:
        click(win, "300 mb Wind Speed")
        win._active = None
        win._build_global()
    finally:
        win._globe_busy = False
        if hasattr(win._owner, "_mapwin_global"):
            del win._owner._mapwin_global

    assert captured.get("log") is not None, "the build was given no log sink"
    captured["log"]("global field: wind at 300 mb ready, 4 jet core(s)")
    assert any("jet core" in s for s in seen), seen
    # and the noise the root-logger relay also picks up stays out of it
    seen.clear()
    captured["log"]("findfont: Font family 'X' not found.")
    assert not seen, "font chatter reached the Engine log"


# --- the globe pages that ship with the installer --------------------------
def _seed_setup(tmp_path, monkeypatch, seeded=("global_300mb.html",), built=()):
    """A fake install: a seed dir with `seeded` in it, and real output trees
    holding `built`. Returns (seed_dir, preview_root)."""
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    for n in seeded:
        (seed / n).write_text("<html>seed</html>")
    prev = tmp_path / "preview"
    (prev / "globe" / "20260902").mkdir(parents=True)
    out = tmp_path / "out"
    (out / "globe" / "20260902").mkdir(parents=True)
    for n in built:
        (prev / "globe" / "20260902" / n).write_text("<html>built</html>")
    monkeypatch.setattr(frostbyte_gui, "SEED_GLOBE_DIR", str(seed))
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    return seed, prev


def test_a_first_launch_finds_the_shipped_globe(tmp_path, monkeypatch):
    """THE POINT OF SHIPPING ONE. With nothing ever built, the lookup the
    landing uses has to come back with the page that shipped — otherwise the
    tab opens on an empty pane for the several minutes the first blend takes,
    which is the whole complaint."""
    seed, _ = _seed_setup(tmp_path, monkeypatch)
    got = owner()._mapwin_globe_product_path("wind300")
    assert got == str(seed / "global_300mb.html")
    assert frostbyte_gui.is_seed_globe(got)
    # and the any-product fallback finds it too
    assert owner()._mapwin_globe_newest() == str(seed / "global_300mb.html")


def test_a_real_build_always_beats_the_shipped_one(tmp_path, monkeypatch):
    """LAST RESORT MEANS LAST. The seed is a file dpkg wrote, so its mtime is
    whatever the install happened to give it — newer than a build the user
    made yesterday, quite possibly. If the lookup ranked by time the shipped
    sample could win, and the tab would keep showing the sky from release day
    over the map you actually built. So it is not ranked at all: it is only
    consulted when nothing else answered."""
    seed, prev = _seed_setup(tmp_path, monkeypatch,
                             built=("global_300mb.html",))
    real = prev / "globe" / "20260902" / "global_300mb.html"
    os.utime(real, (1, 1))                       # the build is ANCIENT
    seeded = seed / "global_300mb.html"
    assert os.path.getmtime(seeded) > os.path.getmtime(real)

    got = owner()._mapwin_globe_product_path("wind300")
    assert got == str(real), "the shipped sample outranked a real build"
    assert not frostbyte_gui.is_seed_globe(got)


def test_a_product_with_no_seed_still_answers_nothing(tmp_path, monkeypatch):
    """Only the landing product is shipped. Asking for one that was neither
    built nor seeded must come back None, not somebody else's page."""
    _seed_setup(tmp_path, monkeypatch)
    assert owner()._mapwin_globe_product_path("vort500") is None


def test_the_panel_says_when_it_is_showing_the_shipped_sample(
        win, tmp_path, monkeypatch):
    """A seeded map is a real map of the right product — which is what makes
    a first launch open on something — but it is the sky from the day the
    build was cut. On screen, with no note, that is indistinguishable from
    current weather."""
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    f = seed / "global_300mb.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(frostbyte_gui, "SEED_GLOBE_DIR", str(seed))
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: _StubWeb(),
                        raising=False)
    win.show_globe(str(f))
    assert "sample" in win.status.text().lower(), win.status.text()
    assert "not live" in win.status.text().lower()


def test_every_tropical_section_reaches_the_equator():
    """A tropical basin whose frame stops short of latitude 0 hides the ITCZ
    and the genesis belt it exists to watch. NH basins put their SOUTH edge
    on the equator, the SH basin its NORTH edge, and the offshore Caribbean
    sector follows the same rule — as do the picker boxes, so the map you
    click matches the frame you get."""
    import importlib
    for mod, attr in (("atl_weather_maps", "ATL_EXTENT"),
                      ("epac_weather_maps", "EPAC_EXTENT"),
                      ("cpac_weather_maps", "CPAC_EXTENT"),
                      ("weather_maps_wpac", "WPAC_EXTENT")):
        ext = getattr(importlib.import_module(mod), attr)
        assert ext[2] == 0.0, f"{mod}.{attr} starts at {ext[2]}N, not 0"
    import au_weather_maps
    assert au_weather_maps.DOMAINS["AU"]["extent"][3] == 0.0, \
        "the AU basin domain stops short of the equator"
    import us_weather_maps
    assert us_weather_maps.US_SECTORS["prcarib"][1][2] == 0.0, \
        "the Caribbean sector stops short of the equator"
    import fb_pickmap_data
    boxes = {r[0]: r[2] for r in fb_pickmap_data.REGIONS}
    for key in ("atl", "epac", "cpac", "wpac"):
        assert boxes[key][2] == 0, f"picker box {key} disagrees with its engine"
    assert boxes["au"][3] == 0, "picker box au disagrees with its engine"


def test_the_global_view_shares_the_stitchs_engine_guards(win):
    """🌐 Refresh holds the same one engine the stitch and the chart queue
    hold, so it refuses under exactly the same conditions — busy globe,
    chart in flight, or a parameter that names no level."""
    calls = []
    win._owner._mapwin_global = lambda lvl, done, progress=None, log=None: \
        calls.append(lvl)
    try:
        win._globe_busy = True
        win._build_global()
        assert not calls, "a global build started over a running globe"
        win._globe_busy = False

        win._active = object()
        win._build_global()
        assert not calls, "a global build jumped the engine"
        win._active = None

        # A product with NO globe form at all: the Mideast dust chart is a
        # RAP gust/dryness gate with no field on the wire (the shear ladder
        # used to stand here, and stopped being an example of this on
        # 2026-09-17 when the globe learned to build it).
        win._check_only(win._mideast_btn)
        win._active = None
        win._build_global()
        assert not calls, "a product with no globe form built anyway"

        click(win, "300 mb Wind Speed")
        win._active = None
        win._build_global()
        assert calls == ["wind300"]
        assert win._globe_busy, "the queue hold was not taken"
    finally:
        win._globe_busy = False
        if hasattr(win._owner, "_mapwin_global"):
            del win._owner._mapwin_global


def test_the_global_build_releases_the_queue_when_it_lands(win):
    done_cb = {}
    win._owner._mapwin_global = lambda lvl, done, progress=None, log=None: \
        done_cb.update(done=done)
    try:
        click(win, "300 mb Wind Speed")
        win._active = None
        win._queue.clear()      # or done()'s _pump repaints the status line
        win._build_global()
        assert win._globe_busy
        done_cb["done"]("", "upstream models unavailable")
        assert not win._globe_busy, "a failed global build held the queue"
        assert "upstream" in win.status.text()
    finally:
        win._globe_busy = False
        del win._owner._mapwin_global


def _run_global(monkeypatch, tmp_path, body):
    """_mapwin_global against a stub fb_meso_global: a real lane, a real
    interpreter, the stub's `body` as its whole program."""
    stub = tmp_path / "stub_meso_global.py"
    stub.write_text("import sys\n" + body)
    monkeypatch.setattr(frostbyte_gui, "_meso_global_script",
                        lambda: str(stub))
    o = owner()
    opened = []
    monkeypatch.setattr(o, "_open_globe_window", opened.append,
                        raising=False)
    got, said = [], []
    o._mapwin_global("wind300", lambda p, e: got.append((p, e)),
                     log=said.append)
    deadline = time.time() + 30
    while not got and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert got, "the global build never reported back"
    return got[0], said, opened


def test_the_global_worker_reports_back_on_every_exit_path(monkeypatch,
                                                           tmp_path):
    """finished fires whatever happens, and says WHY in the exception's own
    words -- the panel's status line is built from it."""
    (path, err), said, opened = _run_global(
        monkeypatch, tmp_path,
        "print('blending', file=sys.stderr, flush=True)\n"
        "raise RuntimeError('no field upstream')\n")
    assert not path and err == "no field upstream", (path, err)
    assert "blending" in said, "the engine's narration never reached the log"
    assert not opened

    (path, err), _, opened = _run_global(monkeypatch, tmp_path,
                                         "print('')\n")
    assert not path and "wrote nothing" in err, (path, err)


def test_the_global_build_runs_in_a_lane_and_opens_what_it_printed(
        monkeypatch, tmp_path):
    """The blend grew the launcher 4 GB in 105 s and kept it (2026-09-24),
    because it ran on a thread in THIS process. It is a lane now: the page
    is whatever path its last stdout line names, and nothing of the engine
    is ever called in here."""
    import fb_meso_global
    monkeypatch.setattr(
        fb_meso_global, "emit_for",
        lambda *a, **k: pytest.fail("the blend ran inside the launcher"))
    page = tmp_path / "global_wind300.html"
    page.write_text("<html></html>")
    (path, err), _, opened = _run_global(
        monkeypatch, tmp_path,
        "print('noise')\n"
        f"print({str(page)!r})\n")
    assert (path, err) == (str(page), ""), (path, err)
    assert opened == [str(page)]


def test_a_lane_error_reads_like_the_exception():
    assert frostbyte_gui._lane_error(
        ["Traceback (most recent call last):", '  File "x", line 1',
         "ValueError: that hour has not happened yet"]) == \
        "that hour has not happened yet"
    assert frostbyte_gui._lane_error(
        ["requests.exceptions.ConnectionError: refused"]) == "refused"
    assert frostbyte_gui._lane_error(["just a line"]) == "just a line"
    assert frostbyte_gui._lane_error([]) is None


def test_the_stitch_worker_is_a_daemon_thread_not_a_qthread():
    """Closing the app mid-stitch must end the process. The QThread this
    used to be was parented to the window, so quitting destroyed it under
    its running OS thread ('QThread: Destroyed while thread is still
    running') and the orphan kept the interpreter from finalizing — tile
    logs went on landing in a terminal that never got its prompt back.
    ProductRenderWorker's daemon start is the convention; the stitch takes
    the same one, with the worker QObject left on the UI thread so its
    signals cross queued."""
    import inspect
    src = inspect.getsource(frostbyte_gui.WeatherLauncherApp._mapwin_globe)
    assert "daemon=True" in src, "the stitch thread outlives app close again"
    # Constructor calls, not the word: the comments explaining WHY the
    # QThread went away have every right to name it.
    assert "QThread(" not in src, "the stitch went back to a QThread"
    assert ".moveToThread(" not in src, (
        "a worker moved off the UI thread emits direct, not queued")


def test_the_stitch_reports_back_on_every_exit_path(monkeypatch):
    """finished must fire even when nothing stitched, and it must land on
    the UI thread — a missed emit strands the panel globe-busy with the
    queue held forever, which is the failure with no symptom but silence."""
    monkeypatch.setattr(fb_mapwin, "stitch_jobs", lambda: [])
    got = []
    owner()._mapwin_globe(30000, "300", lambda p, e: got.append((p, e)))
    deadline = time.time() + 15
    while not got and time.time() < deadline:
        app.processEvents()
        time.sleep(0.01)
    assert got, "the stitch never reported back"
    path, err = got[0]
    assert not path and "no region" in err, (path, err)


def test_the_reopen_finds_previews_and_kept_copies(tmp_path, monkeypatch):
    """Newest mtime wins across BOTH trees and both preview layouts (dated,
    and the undated one builds before the scheme change left behind) — 'the
    one I just built' and 'the one I kept yesterday' arrive on the same
    click, and recency is the only tiebreak that matches what was meant."""
    import fb_paths
    prev = tmp_path / "preview"
    out = tmp_path / "output"
    old = prev / "globe" / "stitched_500mb.html"          # undated layout
    dated = prev / "globe" / "20260829" / "stitched_300mb.html"
    kept = out / "globe" / "20260828" / "stitched_300mb.html"
    for i, p in enumerate([old, kept, dated]):            # dated is newest
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("<html></html>")
        os.utime(p, (1000 + i, 1000 + i))
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(out))
    shown = []
    monkeypatch.setattr(owner(), "_open_globe_window", shown.append)
    assert owner()._mapwin_globe_reopen() == str(dated)
    assert shown == [str(dated)]
    # a GLOBAL data build outranks every stitched picture page, however
    # stale its mtime: the stitch cannot cover the poles or answer the
    # hover, and a template rebake once made one LOOK newest and landed
    # the pane on a paste-up with a hole where the polar data belongs
    glb = prev / "globe" / "20260829" / "global_300mb.html"
    glb.write_text("<html></html>")
    os.utime(glb, (500, 500))                             # oldest of all
    assert owner()._mapwin_globe_newest() == str(glb)
    # With nothing built anywhere, the SHIPPED page stands in -- the same
    # last resort the landing takes, and for the same reason: 🧵 Last
    # answering "no globe to reopen" while a perfectly good one sits in the
    # install is a worse answer than opening it. The panel says on its status
    # line that it is the sample.
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT",
                        str(tmp_path / "nowhere"))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path / "nowhere2"))
    got = owner()._mapwin_globe_reopen()
    assert got and frostbyte_gui.is_seed_globe(got)
    # and with no seed either, None -- the panel's status line handles it
    monkeypatch.setattr(frostbyte_gui, "SEED_GLOBE_DIR",
                        str(tmp_path / "no-seed"))
    assert owner()._mapwin_globe_reopen() is None
    assert shown == [str(dated), got], "an empty scan still opened a window"


# ---------------------------------------------------------------------------
# The Saved-look choice -- how 💾 Save (and the launcher) file a chart
# ---------------------------------------------------------------------------
# The panel on screen is ALWAYS the minimal look (fb_banner.LITE via
# fb_figcapture); the dropdown only decides what a SAVED copy looks like.
# Minimal saves exactly what's on screen (the keep-a-preview path); Broadcast
# (TV) re-renders through the launcher, because the LITE figure cannot grow
# its plate, emblem and watermark after the fact.

class _SaveHost(QWidget):
    """Owner stub for the save tests: records what the panel hands it."""

    def __init__(self, look="tv"):
        super().__init__()
        self.spawned = []
        self.kept = []
        self.look = look

    def saved_look(self):
        return self.look

    def set_saved_look(self, value):
        self.look = value

    def _spawn_job(self, command, output_image_name=None, want_anim=False,
                   interactive=None):
        self.spawned.append((list(command), output_image_name, interactive,
                             want_anim))

    def _keep_mesoanalysis_preview(self, fig, label, where):
        self.kept.append((fig, label, where))
        return "/dev/null"


@pytest.fixture
def save_win():
    host = _SaveHost()
    w = fb_mapwin.MesoPanel(
        host, frostbyte_gui.WeatherLauncherApp._mapwin_script,
        lambda *a: None)
    w._render = lambda cmd, ok, log, err: None
    # Same pin as the win fixture: these test the CHART/save flows, which
    # are region-relative, and the panel opens on Global now.
    w.region.setCurrentText("United States")
    pw = QWidget()
    pw._fb_page = Page(plt.figure(), title="a chart on screen")
    w._page_widget = pw
    return host, w


def test_save_hands_the_figure_to_preview(save_win):
    """The on-screen figure, kept: instant, no re-render, and it lands on
    the Preview deck. The panel's ONLY save road now."""
    host, w = save_win
    w._save_current()
    assert host.kept and not host.spawned


def test_the_strip_carries_no_saved_look_picker(save_win):
    """Evan, 2026-09-19: "this drop down menu needs to be removed because it
    should always be set to minimal. The broadcast option belongs in the
    products tab with the regular charts." So the combo is gone from this
    panel, the module's twin of the token table went with it, and no save
    from here consults the owner's setting -- the owner below says "tv" and
    the figure is still kept as-is."""
    host, w = save_win
    assert host.saved_look() == "tv"
    assert not hasattr(w, "saved_look")
    assert not hasattr(fb_mapwin, "SAVED_LOOKS")
    assert not any(isinstance(c, QComboBox)
                   and c not in (w.region, w.sector)
                   for c in w.findChildren(QComboBox))
    w._save_current()
    assert host.kept and not host.spawned


def test_no_save_from_this_panel_ever_spawns_a_render(save_win):
    """The broadcast branch queued a launcher job for the checked button.
    It is gone: an empty panel refuses in words, and a full one keeps
    pixels. Nothing here starts an engine."""
    host, w = save_win
    w._page_widget = None
    w._save_current()
    assert not host.spawned and not host.kept


def _globe_up(w, path="/tmp/a_globe.html"):
    """Put the panel in the state it actually opens in: the globe pane on
    screen. The real pane holds a WebEngine view, which the offscreen
    platform will not build, so this stands a bare widget in its place --
    every path under test reads `stack.currentWidget() is _globe_pane` and
    `_globe_path`, not the browser."""
    pane = QWidget()
    w.stack.addWidget(pane)
    w._globe_pane = pane
    w._globe_path = path
    w.stack.setCurrentWidget(pane)
    return pane


class _FakePage:
    """A page that answers the exporter call straight back, so the save's
    whole road is exercised without a real web process."""

    def __init__(self, reply):
        self._reply = reply

    def runJavaScript(self, js, cb):
        cb(self._reply)


class _FakeWeb:
    def __init__(self, reply, grabbed=None):
        self._page = _FakePage(reply)
        self._grabbed = grabbed if grabbed is not None else QPixmap()

    def page(self):
        return self._page

    def grab(self):
        return self._grabbed


def _png_data_url(w=8, h=6, color="#123456"):
    pm = QPixmap(w, h)
    pm.fill(QColor(color))
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    pm.save(buf, "PNG")
    return ("data:image/png;base64,"
            + base64.b64encode(bytes(buf.data())).decode("ascii"))


def test_save_on_the_globe_lands_on_the_preview_deck(save_win):
    """Evan: 'when i click save in the mesoanalysis window, it needs to
    show up here' -- the Preview deck -- 'so it can go through caching
    first.'

    The globe is the panel's main view and an analysis click routes there
    instead of drawing a chart, so there is no figure behind it and the
    save used to read `page is None` and return, silently. It now takes
    the same road the chart takes: preview scratch, then the deck, and the
    deck's own 💾 Save is what files it in the output tree. It must NOT
    go straight to the output folder -- that is the globe pane's own
    button, a different keep, and it keeps the interactive HTML."""
    host, w = save_win
    w._page_widget = None                  # no chart was ever drawn
    _globe_up(w)
    w._globe_web = _FakeWeb(_png_data_url())
    got = []
    host._keep_globe_capture = lambda pm, label, where: (
        got.append((pm.width(), pm.height(), label)) or "/dev/null")
    host._keep_preview = lambda path: pytest.fail(
        "the strip save filed the globe straight to the output tree")
    w._save_current()
    assert got, "the globe never reached the product window"
    assert got[0][:2] == (8, 6), "what was kept is not the page's own pixels"
    assert "Sent to the Preview tab" in w.status.text()
    assert not host.kept, "a globe must not go down the chart's figure path"


def test_the_globe_capture_comes_from_the_page_not_the_widget(save_win):
    """A QWebEngineView renders through its own compositor, and a NESTED
    one grabs back blank white here while the same view grabs fine
    top-level. So the pixels come from the page's own exporter, and the
    widget grab is only the fallback for an older globe on disk that has
    no exporter in it."""
    host, w = save_win
    w._page_widget = None
    _globe_up(w)
    white = QPixmap(40, 40)
    white.fill(QColor("white"))
    w._globe_web = _FakeWeb(_png_data_url(9, 9, "#204060"), grabbed=white)
    got = []
    host._keep_globe_capture = lambda pm, label, where: (
        got.append((pm.width(), pm.height())) or "/dev/null")
    w._save_current()
    assert got and got[0] == (9, 9), "the widget grab won over the page"


def test_a_blank_capture_is_refused_rather_than_filed(save_win):
    """A compositor that declined to draw hands back a perfectly good
    pixmap full of one colour. Filing that as a chart is worse than not
    saving: it looks like a product and carries nothing."""
    host, w = save_win
    w._page_widget = None
    _globe_up(w)
    white = QPixmap(60, 40)
    white.fill(QColor("white"))
    w._globe_web = _FakeWeb(None, grabbed=white)      # no exporter, blank grab
    host._keep_globe_capture = lambda *a: pytest.fail(
        "a blank capture was filed")
    w._save_current()
    assert "Could not capture" in w.status.text()


def test_the_owner_files_the_globe_in_the_preview_cache_as_an_image():
    """The globe reaches the product window as a picture -- written into the
    SAME preview scratch layout a launcher run writes, so the window cannot
    tell this slide from any other and its 💾 Save carries it out unchanged.

    It used to land on the Preview tab's deck; the deck's products moved to
    the product window, and a capture is a product. This is also WHY that
    window accumulates: captures arrive one at a time, and a window that
    replaced its stack would erase each one with the next."""
    app_ = owner()
    app_._product_win = None
    app_._product_popups = []
    pm = QPixmap(24, 18)
    pm.fill(QColor("#1b3a5c"))
    path = app_._keep_globe_capture(pm, "1000-500 mb Thickness",
                                         "Global · analysis")
    assert path and os.path.exists(path)
    norm = path.replace(os.sep, "/")
    # Under the preview scratch, in the <product>/<YYYYMMDD>/ layout the
    # deck and the scratch sweep understand. Against PREVIEW_ROOT rather
    # than the literal "/cache/preview/...": the cache is wherever
    # FROSTBYTE_CACHE says, which is a throwaway directory for the whole
    # suite (conftest), and pinning the default layout's spelling made
    # this test fail over a path that was exactly right.
    root = frostbyte_gui.PREVIEW_ROOT.replace(os.sep, "/").rstrip("/")
    assert norm.startswith(root + "/"), f"{norm} is outside {root}"
    assert re.search(r"/mesoanalysis/\d{8}/[^/]+$", norm), norm
    assert path.endswith(".png")
    win = app_._product_win
    assert win is not None and win.paths() == [path]
    # A static slide is named by its file (that is what the jump box shows);
    # the human label rides on the run title, which the window bar carries.
    assert "1000-500 mb Thickness" in win._run_title
    assert win._slides[-1].title == os.path.basename(path)
    win.close()
    os.remove(path)


def test_a_save_that_cannot_happen_says_why(save_win):
    """Rule: no silent no-op. Every way out of the save reports. An empty
    panel is the one case that must still refuse -- there is nothing on
    screen to keep."""
    host, w = save_win
    w._page_widget = None                  # nothing drawn, no globe either
    w.status.setText("")
    w._save_current()
    assert w.status.text().startswith("⚠"), w.status.text()
    assert not host.spawned and not host.kept


def test_the_saved_look_is_one_choice_wherever_it_is_offered():
    """ONE choice, offered beside the Generate buttons it governs -- on
    Products, and since 2026-09-19 on the Tropical rail as well, because the
    dropdown now governs the tropical and specialty engines too and one that
    only exists on another tab is a feature nobody finds. Every copy is
    registered, so setting it anywhere sets it everywhere.

    The FB_LITE env still rides only on the commands whose header knows what
    Minimal means -- a state map keeps its gel bar whatever the dropdown says,
    and Broadcast means no extra env at all. The Browse strip carried a twin
    combo until Evan had it removed (2026-09-19); nothing from that panel is
    registered here."""
    w = owner()
    assert len(w._saved_look_combos) >= 2, \
        "the Saved look is offered in fewer places than it governs"
    meso = getattr(w, "_meso", None)
    if meso is not None:
        assert not any(meso.isAncestorOf(cb) for cb in w._saved_look_combos), \
            "the Browse strip grew a Saved-look combo again"
    wm_cmd = [sys.executable, frostbyte_gui.SCRIPT_FILES["conus_maps"], "mslp"]
    trop_cmd = [sys.executable, frostbyte_gui.SCRIPT_FILES["trop_wpac"], "WP24"]
    was = w.saved_look()
    try:
        w.set_saved_look("minimal")
        assert w.saved_look() == "minimal"
        assert all(cb.currentData() == "minimal"
                   for cb in w._saved_look_combos)
        # The look IS the render again (2026-09-20). For a day the engine
        # wrote both from one run and the dropdown chose which opened, which
        # answered "make me the minimal one" by making both.
        assert w._saved_look_env(wm_cmd) == {"FB_LITE": "1"}
        assert w._saved_look_env(trop_cmd) == {"FB_LITE": "1"}
        w.set_saved_look("tv")
        assert all(cb.currentData() == "tv" for cb in w._saved_look_combos)
        assert w._saved_look_env(wm_cmd) is None, \
            "the broadcast plate is the engine's own default"
    finally:
        w.set_saved_look(was)


def test_the_saved_look_picks_which_file_is_opened(tmp_path):
    """Both looks exist on disk now (Evan, 2026-09-19: "I'd like for both of
    them to already exist and have the option of choosing"), so the dropdown
    stopped deciding what gets MADE and started deciding what gets OPENED.

    The plate keeps the name the product chose and the twin hangs off it, so
    this is the one translation between "what the run reported" and "what the
    reader is shown" -- and it falls back to the plate whenever there is no
    twin, which is every product made before today."""
    import fb_banner
    w = owner()
    plate = tmp_path / "WP242026_intensity_20260919_161853.png"
    twin = tmp_path / ("WP242026_intensity_20260919_161853"
                       + fb_banner.MIN_SUFFIX + ".png")
    plate.write_bytes(b"x")
    twin.write_bytes(b"x")
    lonely = tmp_path / "WP242026_older_20260101_000000.png"
    lonely.write_bytes(b"x")
    was = w.saved_look()
    try:
        w.set_saved_look("minimal")
        assert w.look_path(str(plate)) == str(twin)
        assert w.look_path(str(twin)) == str(twin), "already the right look"
        assert w.look_path(str(lonely)) == str(lonely), "no twin -> the plate"
        w.set_saved_look("tv")
        assert w.look_path(str(plate)) == str(plate)
        assert w.look_path(str(twin)) == str(plate), "twin -> back to the plate"
        assert w.look_path(str(lonely)) == str(lonely)
    finally:
        w.set_saved_look(was)


def test_only_the_launcher_names_the_saved_looks():
    """There is ONE table of looks now. fb_mapwin carried a deliberate twin
    of it for the strip's combo; with the combo gone the twin would be a
    second name for a thing only one view offers."""
    assert not hasattr(fb_mapwin, "SAVED_LOOKS")
    assert [v for _l, v in frostbyte_gui.SAVED_LOOKS] == ["tv", "minimal"]


class _SwapWeb(_StubWeb):
    """A stub whose page is LIVE: it answers show_globe's FB_LOAD probe and
    records every script handed to it, so the tests can see which road —
    navigation or payload swap — the panel took."""

    def __init__(self, has_fb_load=True):
        super().__init__()
        self.scripts, self._has = [], has_fb_load

    def page(self):
        return self

    def runJavaScript(self, script, cb=None):
        self.scripts.append(script)
        if cb is not None:
            cb(self._has)


def test_product_switches_are_payload_swaps_not_page_loads(
        win, tmp_path, monkeypatch):
    """Once the pane's viewer has loaded and answered to window.FB_LOAD,
    show_globe hands it each product's fb-data payload over runJavaScript
    instead of navigating: the camera survives the switch, nothing flashes,
    and the page load is only ever paid once. A same-path rebuild (the
    auto-refresher landing) rides the swap too — no reload."""
    blob = '{"meta":{"title":"x"},"tiles":[]}'
    body = ('<html><script type="application/json" id="fb-data">'
            + blob + '</script></html>')
    f1 = tmp_path / "global_300mb.html"
    f1.write_text(body)
    f2 = tmp_path / "global_vort500.html"
    f2.write_text(body)
    web = _SwapWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    assert win.show_globe(str(f1))
    assert web.urls == [str(f1)], "the FIRST show must be a real page load"
    win._globe_load_done(True)          # the page finished loading...
    assert win._globe_web_ready, "...but the FB_LOAD probe never armed"
    assert win.show_globe(str(f2))
    assert web.urls == [str(f1)], "a swap-capable pane navigated anyway"
    assert any(s.startswith("window.FB_LOAD && window.FB_LOAD(" + blob)
               for s in web.scripts), "the payload never reached the page"
    assert win._globe_path == str(f2)
    assert win.show_globe(str(f2))      # rebuilt in place -> swap, not
    assert web.reloads == 0             # reload


def test_a_page_without_FB_LOAD_never_arms_the_swap(
        win, tmp_path, monkeypatch):
    """A globe baked before the one-viewer refactor has no window.FB_LOAD —
    'swapping' into it would run a harmless no-op while the screen kept the
    old product. The load-done probe keeps the navigation road for it."""
    f1 = tmp_path / "global_300mb.html"
    f1.write_text("<html>old page, no payload block</html>")
    f2 = tmp_path / "global_vort500.html"
    f2.write_text("<html>old page too</html>")
    web = _SwapWeb(has_fb_load=False)
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    assert win.show_globe(str(f1))
    win._globe_load_done(True)
    assert not win._globe_web_ready
    assert win.show_globe(str(f2))
    assert web.urls == [str(f1), str(f2)], "an unarmed pane must navigate"


def test_a_page_from_a_newer_viewer_is_loaded_not_swapped_into(
        win, tmp_path, monkeypatch):
    """A swap carries the DATA and nothing else, so it must refuse a page
    built from a different VIEWER.

    The swap road is tried first and wins whenever the page is live, so
    without this the pane keeps whatever viewer it happened to land on for
    the whole session while the numbers under it go on refreshing. That is
    exactly how new station fields (ICAO / ceiling / visibility / flight
    category) stayed invisible against freshly built pages that carried
    them: the payload was current, the drawing code was not.

    Same viewer must still swap — an ordinary product switch has to keep the
    camera."""
    blob = '{"meta":{"title":"x"},"tiles":[]}'
    tag = '<script type="application/json" id="fb-data">'

    def bake(viewer_js, title):
        # Each page wears its own product's <title>, the way
        # fb_web_assets.bake stamps it: the title is not part of the viewer.
        return ("<html><head><title>FrostByte — " + title + "</title></head>"
                "<script>" + viewer_js + "</script>"
                + tag + blob + "</script></html>")

    old = tmp_path / "global_300mb.html"
    old.write_text(bake("function draw(){/* v1 */}", "Global 300 mb Wind"))
    same = tmp_path / "global_vort500.html"       # same viewer, other product
    same.write_text(bake("function draw(){/* v1 */}",
                         "Global 500 mb Vorticity"))
    newer = tmp_path / "global_mslp.html"         # viewer changed underneath
    newer.write_text(bake("function draw(){/* v2, station models */}",
                          "Global Surface Analysis"))

    web = _SwapWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    assert win.show_globe(str(old))
    assert web.urls == [str(old)], "the FIRST show must be a real page load"
    win._globe_load_done(True)
    assert win._globe_web_ready
    assert win._globe_sig, "the live viewer was never fingerprinted"

    assert win.show_globe(str(same))
    assert web.urls == [str(old)], \
        "same viewer: this had to swap, or the camera dies on every switch"

    assert win.show_globe(str(newer))
    assert web.urls == [str(old), str(newer)], \
        "a newer viewer was swapped into instead of loaded — the page would " \
        "keep drawing the old way with fresh data under it"


def test_the_auto_refresh_teardown_survives_a_dead_process():
    """Closing the app mid-build kills the refresher's QProcess, and Qt can
    destroy the wrapper before the finished signal drains — the signal then
    lands in _globe_auto_done holding a dead C/C++ object, and deleteLater
    raised RuntimeError into the shutdown (Evan closed during a fronto700
    build). The handler shrugs that off; closeEvent also disconnects and
    waits so the signal normally never gets that far."""
    class _Dead:
        def deleteLater(self):
            raise RuntimeError("wrapped C/C++ object has been deleted")
    o = owner()
    o._globe_auto_proc = _Dead()
    o._globe_auto_done("wind300", 1)     # non-zero exit: logs and returns
    assert o._globe_auto_proc is None


def test_a_failed_build_cools_its_product_down_instead_of_starving():
    """The failure ledger: a nonzero exit books a linear cooldown (capped),
    a success clears it. Without this a product that always fails is
    always the stalest, wins every rota slot, and starves the planet —
    measured before the fix: two days of rota produced five pages."""
    import time
    o = owner()
    o._globe_auto_fail = {}
    o._globe_book_result("temp700", 1, "auto-refresh")
    n1, t1 = o._globe_auto_fail["temp700"]
    assert n1 == 1 and t1 > time.time()
    o._globe_book_result("temp700", 1, "auto-refresh")
    n2, t2 = o._globe_auto_fail["temp700"]
    assert n2 == 2 and t2 > t1, "the cooldown must grow with each failure"
    for _ in range(40):
        o._globe_book_result("temp700", 1, "auto-refresh")
    _, tcap = o._globe_auto_fail["temp700"]
    assert tcap - time.time() <= frostbyte_gui.GLOBE_FAIL_COOLDOWN_MAX_S + 60, \
        "the cooldown must cap — an outage backs off, it does not banish"
    o._globe_book_result("temp700", 0, "auto-refresh")
    assert "temp700" not in o._globe_auto_fail


def test_the_watch_lane_refuses_the_wrong_moments(monkeypatch):
    """_globe_watch_build starts nothing when the page is already fresh,
    the rota lane already holds the product, the product is cooling down,
    or its own lane is busy — the panel's status wording keys off that
    False, so a refusal must be a clean False, not a spawned build."""
    import time
    o = owner()
    fresh_path = os.path.join(frostbyte_gui.PREVIEW_ROOT, "globe", "x",
                              "global_temp700.html")
    monkeypatch.setattr(o, "_mapwin_globe_product_path",
                        lambda s: fresh_path, raising=False)
    monkeypatch.setattr(os.path, "getmtime", lambda p: time.time())
    monkeypatch.setattr(o, "_globe_watch_proc", None, raising=False)
    monkeypatch.setattr(o, "_globe_auto_sub", None, raising=False)
    monkeypatch.setattr(o, "_globe_auto_fail", {}, raising=False)
    assert o._globe_watch_build("temp700") is False       # fresh on disk

    monkeypatch.setattr(o, "_globe_auto_sub", "temp700", raising=False)
    assert o._globe_watch_build("temp700") is False       # rota has it
    monkeypatch.setattr(o, "_globe_auto_sub", None, raising=False)

    monkeypatch.setattr(o, "_globe_auto_fail",
                        {"temp700": (1, time.time() + 999)}, raising=False)
    assert o._globe_watch_build("temp700") is False       # cooling down
    monkeypatch.setattr(o, "_globe_auto_fail", {}, raising=False)

    monkeypatch.setattr(o, "_globe_watch_proc", object(), raising=False)
    assert o._globe_watch_build("temp700") is False       # lane busy


def test_a_stale_globe_page_kicks_the_watch_lane(monkeypatch):
    """A parameter click that lands on an off-disk page must not leave the
    user parked on it: the panel asks the owner's watch lane to freshen
    the product on screen, and its status says a fresh build is coming
    rather than telling the user to go press Global."""
    o = owner()
    w = fb_mapwin.MesoPanel(o, o._mapwin_script, lambda *a: None)
    kicked = []
    monkeypatch.setattr(o, "_mapwin_globe_product_path",
                        lambda s: "/tmp/global_temp700.html", raising=False)
    monkeypatch.setattr(o, "_globe_watch_build",
                        lambda s: kicked.append(s) or True, raising=False)
    monkeypatch.setattr(w, "show_globe", lambda p: True)
    btn = next(b for btns in w.buttons.values() for b in btns
               if getattr(b, "subcommand", None) == "temp700")
    assert w._globe_click(btn)
    assert kicked == ["temp700"], "the watch lane was never asked"
    assert "fresh one is building" in w.status.text()


def test_the_boxology_switch_drives_the_globe_page(win, tmp_path, monkeypatch):
    """The thickness globe carries its boxology bands in the payload; the
    panel's Boxology checkbox turns them on and off LIVE via window.FB_BOX
    — no rebuild, no reload, the chart's own opt-in semantics. The state
    is pushed when the page arms, after every payload swap, and on every
    toggle."""
    blob = '{"meta":{"title":"x"},"tiles":[]}'
    body = ('<html><script type="application/json" id="fb-data">'
            + blob + '</script></html>')
    f1 = tmp_path / "global_thickness.html"
    f1.write_text(body)
    web = _SwapWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    win.boxology.setChecked(False)
    assert win.show_globe(str(f1))
    win._globe_load_done(True)               # arm -> pushes current state
    assert any("FB_BOX(false)" in s for s in web.scripts), (
        "arming the page never told it the switch position")
    web.scripts = []
    win.boxology.setChecked(True)            # toggle -> live push
    assert any("FB_BOX(true)" in s for s in web.scripts), (
        "the Boxology toggle no longer reaches the loaded page")
    web.scripts = []
    f2 = tmp_path / "global_mslp.html"
    f2.write_text(body)
    assert win.show_globe(str(f2))           # swap -> state re-pushed
    assert any("FB_BOX(true)" in s for s in web.scripts)


def test_the_isotherm_switch_drives_the_globe_page(win, tmp_path, monkeypatch):
    """The surface globe carries the chart's 5 degF isotherms in its
    payload; the panel's Isotherms checkbox turns them on and off LIVE
    through the viewer's own layer switch — no rebuild, no reload. Pushed
    when the page arms, after every payload swap, and on every toggle,
    exactly like Boxology beside it.

    ON at construction, and that is part of the contract: the lines are
    already in the page and the chart draws them, so the switch exists to
    take them AWAY, not to go and get them."""
    blob = '{"meta":{"title":"x"},"tiles":[]}'
    body = ('<html><script type="application/json" id="fb-data">'
            + blob + '</script></html>')
    f1 = tmp_path / "global_mslp.html"
    f1.write_text(body)
    web = _SwapWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    assert win.globe_iso.isChecked(), "the isotherms opened hidden"
    assert win.show_globe(str(f1))
    win._globe_load_done(True)               # arm -> pushes current state
    assert any("FB_LAYER('iso', true)" in s for s in web.scripts), (
        "arming the page never told it the switch position")
    web.scripts = []
    win.globe_iso.setChecked(False)          # toggle -> live push
    assert any("FB_LAYER('iso', false)" in s for s in web.scripts), (
        "the Isotherms toggle no longer reaches the loaded page")
    web.scripts = []
    f2 = tmp_path / "global_thickness.html"
    f2.write_text(body)
    assert win.show_globe(str(f2))           # swap -> state re-pushed
    assert any("FB_LAYER('iso', false)" in s for s in web.scripts)


def test_both_globe_switches_ride_one_push(win, tmp_path, monkeypatch):
    """Boxology and Isotherms are pushed TOGETHER at the two moments state
    has to be re-asserted — a page arming and a payload swapped under a
    live one. Pinned as a pair because the failure mode is silent: a third
    switch wired to only one of those sites looks right on every toggle and
    is simply wrong after the next product change."""
    body = ('<html><script type="application/json" id="fb-data">'
            '{"meta":{"title":"x"},"tiles":[]}</script></html>')
    f1 = tmp_path / "global_mslp.html"
    f1.write_text(body)
    web = _SwapWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    win.boxology.setChecked(True)
    win.globe_iso.setChecked(False)
    assert win.show_globe(str(f1))
    web.scripts = []
    win._globe_load_done(True)
    armed = " ".join(web.scripts)
    assert "FB_BOX(true)" in armed and "FB_LAYER(\'iso\', false)" in armed, \
        f"arming pushed only some of the panel's switches: {web.scripts}"
    web.scripts = []
    f2 = tmp_path / "global_thickness.html"
    f2.write_text(body)
    assert win.show_globe(str(f2))
    swapped = " ".join(web.scripts)
    assert ("FB_BOX(true)" in swapped
            and "FB_LAYER(\'iso\', false)" in swapped), \
        f"a payload swap pushed only some of them: {web.scripts}"


def test_the_panel_lands_on_the_checked_product_not_just_the_newest(
        win, tmp_path, monkeypatch):
    """Evan: "i want wind 300 to be the first thing people see." 300 mb Jet
    is the parameter checked at construction -- "where a synoptic look
    starts" -- so the landing shows ITS newest build, and only falls back to
    whatever globe is newest when that product has never been built."""
    own = tmp_path / "global_300mb.html"
    own.write_text("<html></html>")
    other = tmp_path / "global_mslp.html"
    other.write_text("<html></html>")
    web = _StubWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_newest",
                        lambda: str(other), raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: str(own) if sub == "wind300" else None,
                        raising=False)
    win.land_on_globe()
    assert web.urls == [str(own)], "the landing ignored the checked product"


def test_only_one_thing_lands_the_globe(win, monkeypatch):
    """land_on_globe is the boot lander -- it runs behind the splash and
    again on first show. warm_start must NOT navigate as well: two
    show_globe calls race, the second interrupts the first's load, and the
    pane comes up WHITE. warm_start's job on Global is only to decline to
    render a chart nobody asked for."""
    calls = []
    monkeypatch.setattr(win, "show_globe", lambda p: calls.append(p) or True)
    win.region.setCurrentText("Global")
    win.warm_start()
    assert calls == [], "warm_start navigated the globe pane"


class _StubLoadingWeb(_StubWeb):
    """A stub web view that can REPORT, the way a QWebEngineView does: the
    boot window's wait is on loadFinished, so a stub without it would make
    every landing look like it never came up."""
    loadFinished = pyqtSignal(bool)

    def setUrl(self, url):
        super().setUrl(url)             # the load is now in flight, not done


def test_the_landing_is_not_ready_until_its_page_has_loaded(
        win, tmp_path, monkeypatch):
    """Evan: "the 300 mb wind chart should be loaded when the splash screen
    of the app closes ... not be white." A QWebEngineView handed a URL and
    nothing else paints a blank rectangle the size of the map, so the boot
    window waits on THIS: True only once the page it navigated to has
    finished loading."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    web = _StubLoadingWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: str(f), raising=False)
    assert win.globe_ready(), "a panel that never landed is not something to wait on"
    win.land_on_globe()
    assert not win.globe_ready(), "the boot would close the splash over a loading page"
    web.loadFinished.emit(True)
    assert win.globe_ready()
    # and a navigation away puts it back in flight
    g = tmp_path / "global_500mb.html"
    g.write_text("<html></html>")
    win.show_globe(str(g))
    assert not win.globe_ready()
    # a load that FAILED still ends the wait: a broken page does not get
    # better for being sat on, and the splash is not the place to find out
    web.loadFinished.emit(False)
    assert win.globe_ready()


def test_a_web_view_that_cannot_report_is_never_waited_on(
        win, tmp_path, monkeypatch):
    """A view with no loadFinished (an older Qt, a stub) will never say it
    landed. Waiting on that would spend the boot window's whole leash on
    silence, so it reads as ready."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: _StubWeb(),
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: str(f), raising=False)
    win.land_on_globe()
    assert win.globe_ready()


def test_a_sizeless_view_cannot_claim_the_landing_is_ready(
        win, tmp_path, monkeypatch):
    """The OTHER half of the wait -- the half 4cd80dc fixed on the storm
    globe and left off this one.

    A QWebEngineView that has never been laid out hands its page no size and
    the canvas comes out one pixel square. loadFinished fires over that quite
    happily, so "the page finished loading" alone reported ready over a map
    that had drawn nothing, and the tab opened black. _layout_web_tabs is
    what normally keeps it from happening; this is what catches it when that
    pass misses -- it matches on tab NAMES, so a rename is all it takes."""
    f = tmp_path / "global_300mb.html"
    f.write_text("<html></html>")
    web = _StubLoadingWeb()
    monkeypatch.setattr(owner(), "_mapwin_web_view", lambda: web,
                        raising=False)
    monkeypatch.setattr(owner(), "_mapwin_globe_product_path",
                        lambda sub: str(f), raising=False)
    win.land_on_globe()
    web.loadFinished.emit(True)
    assert win.globe_ready(), "a laid-out view that finished loading is ready"

    web.resize(1, web.height())
    assert not win.globe_ready(), (
        "a one-pixel view claimed it had a drawn map on it")


def test_the_boot_starts_the_landing_before_it_waits_on_it():
    """The two halves of "ready to browse when the splash closes": the
    landing is started with the imagery fetches, and the wait for it comes
    after them -- so the page loads THROUGH those seconds instead of after
    them. Started later than the wait would mean waiting the full leash on
    every launch."""
    import inspect
    src = inspect.getsource(
        frostbyte_gui.WeatherLauncherApp.prewarm_imagery)
    start = src.index("meso.land_on_globe()")
    wait = src.index("boot.wait(meso.globe_ready")
    assert start < wait, "the boot waits on a landing it has not started"
    assert src.index("panel.warm()") < start, (
        "the landing no longer overlaps the imagery fetches")


def test_the_embedded_pane_is_dark_before_its_page_paints():
    """Qt paints a web view WHITE until the document has a background of its
    own, which is the white pane itself while a page loads. The pane is
    given the viewer's own background instead.

    ASKED OF THE VIEW, not of the source. This used to read the text of
    _mapwin_web_view looking for setBackgroundColor, and when the four
    copies of that dance were folded into make_web_view the test failed on a
    string having moved while the pane was as dark as it ever was. What it
    is about is the colour, and the colour can simply be read back."""
    if not frostbyte_gui.HAVE_WEBENGINE:
        pytest.skip("QtWebEngine is not installed here; the launcher builds no web view")
    view, _page = frostbyte_gui.make_web_view()
    assert view.page().backgroundColor().name().lower() == \
        frostbyte_gui.C("terminal_bg").lower()
    # and the meso pane asks for one WITHOUT turning that off
    import inspect
    src = inspect.getsource(
        frostbyte_gui.WeatherLauncherApp._mapwin_web_view)
    assert "make_web_view(" in src
    assert "background=False" not in src
