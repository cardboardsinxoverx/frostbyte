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

5. The cache key carries EVERY input. Same parameter at a different sector,
   hour or model is a different chart. A key that forgot one would serve a
   stale image under the right label -- the failure mode with no symptom.

6. The US sector list spans two engines, and the RAP-only parameters GREY OUT
   on a GFS sector rather than vanishing. A button that disappears reads as a
   bug; one that greys out reads as a fact about the data.

7. Pop out and put back REPARENT one panel; they never build a second. A second
   panel would mean a second cache and a second render queue racing the first
   through one shared engine (see 3), so the cache, the queue and the chart on
   screen all have to survive the round trip intact.
"""
import os
from datetime import datetime, timezone

# Qt first, at module scope: the platform plugin is chosen before frostbyte_gui
# imports, and the QApplication exists before the first widget.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import matplotlib.pyplot as plt                          # noqa: E402
import pytest                                            # noqa: E402
from PyQt6.QtCore import Qt                              # noqa: E402
from PyQt6.QtWidgets import (QApplication, QComboBox,    # noqa: E402
                             QPushButton)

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


def forecast(w, hours=None, model=None):
    """Put the panel on the FORECAST tab, the way a user does before an hour
    or a model means anything. Analysis is tab 0 and answers F000 whatever the
    box remembers, so every forecast test has to come through here."""
    w.modes.setCurrentIndex(fb_mapwin.MODE_FORECAST)
    if hours is not None:
        w.fhr.setText(str(hours))
        # setText is silent; a person typing an hour finishes editing, which is
        # the signal the panel listens to (and what moves the time bar).
        w.fhr.editingFinished.emit()
    if model is not None:
        w.model.setCurrentText(model)
    return w


@pytest.fixture
def win():
    """A FRESH map window per test, with rendering stubbed out.

    Fresh because almost everything here is about render/cache/queue state, and
    a window carried between tests would make each one depend on the last.
    Construction is cheap; only the owner is not.
    """
    w = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    w.calls = []
    w._render = lambda cmd, ok, log, err: w.calls.append((cmd, ok, log, err))
    w._paint = lambda page: None            # no real canvas in a test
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
    assert win._checked().text() == fb_mapwin.DEFAULT_PARAM == "300 mb Jet"


def test_it_lives_in_the_tab_bar(win):
    """It is a TAB, not a button hidden on another tab's toolbar -- and the
    Regional Maps tab keeps its save-a-PNG workflow untouched."""
    w = owner()
    assert "Mesoanalysis" in w._tab_pages
    assert w._meso.parentWidget() is w._tab_pages["Mesoanalysis"]
    from PyQt6.QtWidgets import QPushButton as _QPB
    assert not [b for b in w._tab_pages["Regional Maps"].findChildren(_QPB)
                if "Mesoanalysis" in b.text()]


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
    click(win, "500 mb Vorticity")
    assert win._queue, "prefetch did not start after a click"


def test_prefetch_can_be_turned_off(win):
    click(win, "500 mb Vorticity")
    assert len(win._queue) > 5
    win.prefetch.setChecked(False)
    assert not win._queue
    # A click still queues ITSELF — that is the user asking, not prefetch.
    # What must not come back is the rest of the category behind it.
    click(win, "500 mb Wind")
    assert [k[2] for k in win._queue] == ["wind500"], \
        "prefetch re-armed itself while switched off"


def test_prefetch_only_covers_the_open_category(win):
    click(win, "500 mb Vorticity")
    queued = {k[2] for k in win._queue} | {win._active[2]}
    upper = {s for lab, s, e in dict(fb_mapwin.CATEGORIES)["Upper Air"]}
    assert queued <= upper, "prefetch reached outside the open tab"


# ---------------------------------------------------------------------------
# Rules 3 and 4 -- the queue
# ---------------------------------------------------------------------------
def test_only_one_render_is_ever_in_flight(win):
    """Rule 3. This is a correctness rule, not a politeness one."""
    click(win, "500 mb Vorticity")
    assert len(win.calls) == 1
    click(win, "300 mb Jet")            # while the first is still running
    click(win, "850 mb Temperature")
    assert len(win.calls) == 1, "a second render started before the first ended"
    finish(win)
    assert len(win.calls) == 2


def test_a_click_jumps_the_prefetch_queue(win):
    """Rule 4."""
    click(win, "500 mb Vorticity")      # running; 22 prefetch jobs behind it
    assert len(win._queue) > 5
    want = click(win, "200 mb Jet")     # clicked while prefetch is stacked up
    assert win._queue[0][2] == want.subcommand, \
        "the clicked parameter is not next in line"
    finish(win)
    assert win._active[2] == want.subcommand


def test_the_queue_drains_in_order(win):
    click(win, "500 mb Vorticity")
    first = win._active[2]
    nxt = win._queue[0][2]
    finish(win)
    assert first != nxt and win._active[2] == nxt


@pytest.mark.parametrize("change", [
    lambda w: w.sector.setCurrentText("SPC: Southeast"),
    lambda w: forecast(w, 24),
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
    click(win, "500 mb Vorticity")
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
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
    n = len(win.calls)
    click(win, "500 mb Vorticity")
    assert len(win.calls) == n, "a cached chart was re-rendered"
    assert "cached" in win.status.text()


@pytest.mark.parametrize("change,field", [
    (lambda w: w.sector.setCurrentText("SPC: Southeast"), "sector"),
    (lambda w: forecast(w, 24), "forecast hour"),
    (lambda w: (w.sector.setCurrentText("CONUS"),
                forecast(w, 24, "HRRR")), "model"),
    (lambda w: w.region.setCurrentText("Europe"), "region"),
    (lambda w: w.modes.setCurrentIndex(fb_mapwin.MODE_FORECAST), "tab"),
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
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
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
    """Rule 6. RAP has no grid over any of these, so the shear ladder and the
    925 mb suite cannot be computed — but the buttons stay put."""
    win.sector.setCurrentText("CONUS")
    assert all(b.isEnabled() for b in all_buttons(win) if b.engine == "rap")
    win.sector.setCurrentText(sector)
    rap = [b for b in all_buttons(win) if b.engine == "rap"]
    assert rap and not any(b.isEnabled() for b in rap)
    assert not any(b.isHidden() for b in rap), "greyed out, not hidden"
    assert "RAP only" in rap[0].toolTip()


def test_a_disabled_parameter_cannot_stay_selected(win):
    """Standing on effective shear and moving to Hawaii would otherwise leave a
    highlighted parameter that does not match the chart on screen."""
    win.sector.setCurrentText("CONUS")
    click(win, "Effective Bulk Shear")
    win.sector.setCurrentText("Hawaii")
    assert win._checked().text() == fb_mapwin.DEFAULT_PARAM
    assert win._checked().isEnabled()


def test_the_model_picker_is_dead_where_there_is_no_choice(win):
    """Offshore US and every OCONUS region are GFS only."""
    forecast(win)
    win.sector.setCurrentText("SPC: Midwest")
    assert win.model.isEnabled()
    win.sector.setCurrentText("Alaska")
    assert not win.model.isEnabled() and win.model.currentText() == "GFS"
    win.region.setCurrentText("Europe")
    assert not win.model.isEnabled()


# ---------------------------------------------------------------------------
# The two tabs
# ---------------------------------------------------------------------------
def test_the_analysis_tab_asks_no_question_about_time(win):
    """It opens on Analysis, and Analysis has no hour and no model on it. The
    controls are HIDDEN, not greyed: a disabled box still asks its question."""
    assert win.modes.currentIndex() == fb_mapwin.MODE_ANALYSIS
    assert win.modes.tabText(0) == "Analysis"
    assert win.modes.tabText(1) == "Forecast"
    assert win.fcst_box.isHidden()
    cmd, _ = win.build_command("wind300")
    assert os.path.basename(cmd[0]) == "weather_maps.py"
    assert "--fhr" not in cmd and "--model" not in cmd


def test_the_forecast_tab_brings_its_two_controls_with_it(win):
    forecast(win)
    assert not win.fcst_box.isHidden()
    assert win.fhr.text() == "12", "a Forecast tab must not open on the analysis"
    assert {win.model.itemText(i) for i in range(win.model.count())} == \
        set(fb_mapwin.FCST_MODELS)
    cmd, why = win.build_command("wind300")
    assert cmd is not None, why
    assert os.path.basename(cmd[0]) == "forecast_maps.py"
    assert cmd[cmd.index("--fhr") + 1] == "12"


def test_the_analysis_tab_ignores_an_hour_the_forecast_tab_remembers(win):
    """Switching back and forth must not leak F+24 into the analysis, and must
    not forget it either -- the box holds your place."""
    forecast(win, 24)
    assert "--fhr" in win.build_command("wind300")[0]
    win.modes.setCurrentIndex(fb_mapwin.MODE_ANALYSIS)
    cmd, _ = win.build_command("wind300")
    assert "--fhr" not in cmd and os.path.basename(cmd[0]) == "weather_maps.py"
    assert win.fhr.text() == "24", "the hour was thrown away"
    forecast(win)
    assert win.build_command("wind300")[0][-2:] == ["--fhr", "24"] or \
        "--fhr" in win.build_command("wind300")[0]


def test_the_model_picker_is_dead_on_the_analysis_tab(win):
    """It is a forecast question. On Analysis there is no run to choose."""
    win.sector.setCurrentText("CONUS")
    assert not win.model.isEnabled()
    forecast(win)
    assert win.model.isEnabled()


def test_switching_tabs_redraws(win):
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
    before = win._want
    forecast(win)
    assert win._want != before, "the forecast tab showed the analysis chart"


def test_the_blend_is_the_default_and_is_a_real_choice(win):
    """It sits in the picker like any other model, and it is what you get
    unless you say otherwise -- the point being that the panel is no longer
    choosing a model behind your back."""
    forecast(win)
    assert win.model.itemText(0) == fb_mapwin.FCST_BLEND
    assert win.model.currentText() == fb_mapwin.FCST_BLEND


@pytest.mark.parametrize("lead,cycle_h,base", [
    (1,  15, "hrrr"),          # near: every cycle posts F18
    (18, 15, "hrrr"),          # ...including the last hour of it
    (24, 14, "hrrr"),          # active cycle ~12Z: synoptic, runs to F48
    (24, 15, "gfs"),           # active cycle ~13Z: hourly, stops at F18
    (48, 14, "hrrr"),          # the synoptic cycle's last hour
    (49, 14, "gfs"),           # past every HRRR cycle
    (120, 14, "gfs"),
])
def test_the_blend_picks_its_base_by_lead(lead, cycle_h, base):
    """High-res near, global far, with the boundary set by what HRRR actually
    posts rather than by its registry maximum."""
    now = datetime(2026, 8, 22, cycle_h, 30, tzinfo=timezone.utc)
    assert fb_mapwin.blend_base_for(lead, now=now) == base


def test_the_blend_reaches_the_engine_as_a_real_model(win):
    """--model has to name something forecast_maps can patch: the blend is
    resolved here, not passed through as a label the engine never heard of."""
    win.sector.setCurrentText("SPC: Southeast")
    forecast(win, 6)
    cmd, why = win.build_command("wind300")
    assert cmd is not None, why
    assert cmd[cmd.index("--model") + 1] in set(fb_mapwin.FCST_MODEL_ARG.values())
    assert fb_mapwin.FCST_BLEND not in cmd


def test_a_single_model_still_overrules_the_blend(win):
    win.sector.setCurrentText("SPC: Southeast")
    forecast(win, 6, "ECMWF")
    cmd, _ = win.build_command("wind300")
    assert cmd[cmd.index("--model") + 1] == "ecmwf"


# ---------------------------------------------------------------------------
# The forecast tab's time bar
# ---------------------------------------------------------------------------
def test_the_bar_belongs_to_the_forecast_tab(win):
    assert win.time_row.isHidden(), "the analysis tab has no hour to scroll"
    forecast(win)
    assert not win.time_row.isHidden()
    assert (win.scrub.minimum(), win.scrub.maximum()) == (0, fb_mapwin.SCRUB_HOURS)


def test_the_bar_and_the_box_are_one_number(win):
    """Two views, not two copies."""
    forecast(win, 6)
    assert win.scrub.value() == 6, "typing in the box did not move the handle"
    win.scrub.setValue(19)
    assert win.fhr.text() == "19", "dragging the handle did not write the box"
    cmd, _ = win.build_command("wind300")
    assert cmd[cmd.index("--fhr") + 1] == "19"


def test_a_lead_past_the_bar_parks_the_handle_without_editing_the_box(win):
    """The box is the value. Clamping a typed 72 down to 24 would be the
    control quietly rewriting the request."""
    forecast(win, 72)
    assert win.scrub.value() == fb_mapwin.SCRUB_HOURS
    assert win.fhr.text() == "72"
    assert win.build_command("wind300")[0][-1] != "--roads"
    assert "72" in win.build_command("wind300")[0]


def test_the_readout_names_the_base_the_lead_resolves_to(win):
    """The answer to 'what drew this' is on screen, not in the argv."""
    win.sector.setCurrentText("SPC: Southeast")
    forecast(win, 6)
    assert "F006" in win.when.text() and "hrrr" in win.when.text()
    win.model.setCurrentText("ECMWF")
    assert "F006" in win.when.text() and "hrrr" not in win.when.text()


def test_dragging_the_bar_draws_once_at_the_end(win):
    """A day of drag is one chart, not twenty-four."""
    forecast(win, 0)
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
    before = win._want
    win.scrub.sliderPressed.emit()
    for h in range(1, 13):
        win.scrub.setValue(h)
        assert win._want == before, f"a render fired mid-drag at F{h:03d}"
        assert f"F{h:03d}" in win.when.text(), "the readout froze"
    win.scrub.sliderReleased.emit()
    assert win._want != before and win.fhr.text() == "12"


def test_the_forecast_tab_fans_the_product_across_the_bar(win):
    """Nearest lead first, and ahead of the category -- the hour beside the one
    you are on is the one you are most likely to scroll onto."""
    forecast(win, 12)
    click(win, "500 mb Vorticity")
    fan = [k for k in win._queue if k[2] == "vort500"]
    assert len(fan) == fb_mapwin.SCRUB_HOURS, "the bar is not fully fanned"
    leads = [k[3] for k in fan]
    assert 12 not in leads, "the lead on screen was queued twice"
    assert [abs(l - 12) for l in leads] == sorted(abs(l - 12) for l in leads)
    tail = [k for k in win._queue if k[2] != "vort500"]
    assert tail and win._queue.index(tail[0]) > win._queue.index(fan[-1])


def test_the_analysis_tab_does_not_fan(win):
    """There is one analysis. Fanning it across leads it does not have would
    queue two dozen copies of the same chart."""
    click(win, "500 mb Vorticity")
    assert [k for k in win._queue if k[2] == "vort500"] == []
    assert all(k[3] == 0 for k in win._queue)


def test_a_fanned_lead_renders_its_own_hour(win):
    """The worker takes the hour off the KEY. Trusting the widget would draw
    the same chart two dozen times under two dozen labels."""
    forecast(win, 0)
    click(win, "500 mb Vorticity")
    finish(win)
    cmd = win.calls[-1][0]
    lead = win._active[3]
    assert lead != 0
    assert cmd[cmd.index("--fhr") + 1] == str(lead)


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


def test_conus_analysis_and_forecast_are_different_engines(win):
    win.sector.setCurrentText("SPC: Southeast")
    assert os.path.basename(win.build_command("wind300")[0][0]) == "weather_maps.py"
    forecast(win, 24)
    cmd, _ = win.build_command("wind300")
    assert os.path.basename(cmd[0]) == "forecast_maps.py"
    assert "--model" in cmd and cmd[cmd.index("--fhr") + 1] == "24"


@pytest.mark.parametrize("region", [r for r in fb_mapwin.REGIONS
                                    if r != "United States"])
def test_oconus_forecasts_are_the_analysis_adapter_at_fhr(region, win):
    win.region.setCurrentText(region)
    analysis = win.build_command("wind300")[0][0]
    forecast(win, 48)
    cmd, _ = win.build_command("wind300")
    assert cmd[0] == analysis
    assert cmd[cmd.index("--fhr") + 1] == "48"


def test_a_model_is_not_asked_past_its_horizon(win):
    win.sector.setCurrentText("CONUS")
    forecast(win, 120, "HRRR")
    cmd, why = win.build_command("wind300")
    assert cmd is None and "F048" in why
    win.fhr.setText("36")
    assert win.build_command("wind300")[0] is not None


def test_a_non_numeric_fhr_is_refused_before_anything_runs(win):
    forecast(win, "tomorrow")
    click(win, "500 mb Vorticity")
    assert win._active is None and not win.calls
    assert "whole number" in win.status.text()


@pytest.mark.parametrize("region", list(fb_mapwin.REGIONS))
def test_every_region_resolves_to_a_script_that_exists(region, win):
    win.region.setCurrentText(region)
    forecast(win)
    for fhr in ("", "24"):
        win.fhr.setText(fhr)
        cmd, why = win.build_command("wind300")
        assert cmd is not None, f"{region} @ {fhr!r}: {why}"
        assert os.path.exists(cmd[0]), f"{region} @ {fhr!r}: missing {cmd[0]}"


def test_a_parameter_with_no_live_figure_says_so(win):
    click(win, "500 mb Vorticity")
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
    for btns in panel.buttons.values():
        for b in btns:
            if b.text() == "500 mb Vorticity":
                panel._on_param(b)
    assert calls, "nothing rendered — the panel served a cached chart"
    calls[-1][1]([Page(plt.figure(), title="500 mb Vorticity")])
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
        assert p.parentWidget() is w._tab_pages["Mesoanalysis"]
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
        assert w._tab_pages["Mesoanalysis"].layout().indexOf(p._stub) >= 0
        assert p.parentWidget() is not w._tab_pages["Mesoanalysis"]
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
    assert p.parentWidget() is w._tab_pages["Mesoanalysis"]
    assert (len(p._cache), len(p._queue), p._checked().text()) == before


def test_changing_the_sector_before_any_click_draws_nothing():
    """A parameter is highlighted from construction, so without a gate the
    saved-state restore at startup would kick off a render nobody asked for."""
    p = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    calls = []
    p._render = lambda *a: calls.append(a)
    p.sector.setCurrentText("SPC: Southeast")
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
    click(win, "500 mb Vorticity")
    assert win._user_clicked is True and len(win._queue) > 5


def test_warm_start_is_idempotent(win):
    """Called twice, the second finds the chart cached and touches nothing."""
    win.warm_start()
    finish(win, "300 mb Jet")
    n = len(win.calls)
    win.warm_start()
    assert len(win.calls) == n, "a cached opening chart was re-rendered"


def test_warm_start_never_interrupts_a_render_in_flight(win):
    click(win, "500 mb Vorticity")
    n = len(win.calls)
    win.warm_start()
    assert len(win.calls) == n


# ---------------------------------------------------------------------------
# The boot window WAITS on the opening chart
# ---------------------------------------------------------------------------
# prewarm_imagery blocks on warm_landed(), so the tab is finished when the
# window opens rather than showing "Drawing…" at a user who has just arrived.
# Every one of these is a way the launcher could hang forever if the predicate
# only went true on success.
def test_the_opening_chart_is_not_landed_until_it_lands(win):
    assert win.warm_landed() is False
    win.warm_start()
    assert win.warm_landed() is False, "released the boot window before drawing"
    finish(win, "300 mb Jet")
    assert win.warm_landed() is True


def test_a_failed_opening_render_still_releases_the_boot_window(win):
    """A dead THREDDS must release the launcher when the render gives up, not
    hold it for the whole 240 s cap."""
    win.warm_start()
    win.calls[-1][3]("THREDDS unreachable")      # the error callback
    assert win.warm_landed() is True


def test_a_product_that_draws_nothing_releases_the_boot_window(win):
    win.warm_start()
    win.calls[-1][1]([])                          # no pages
    assert win.warm_landed() is True


def test_an_already_cached_opening_chart_does_not_hang_the_boot(win):
    """Nothing is dispatched, so no completion callback ever fires -- the
    predicate has to notice that for itself or the boot window waits on a
    render that was never started."""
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
    """CONUS, 300 mb winds, roads off -- every launch, no exceptions.

    Built FRESH rather than read off owner()._meso: that panel is shared across
    this module and earlier tests have clicked around in it, so asserting on it
    would be asserting on their leftovers instead of on what a launch gives you.
    """
    p = fb_mapwin.MesoPanel(owner(), owner()._mapwin_script, lambda *a: None)
    assert p.region.currentText() == "United States"
    assert p.sector.currentText() == "CONUS"
    assert p._checked().text() == fb_mapwin.DEFAULT_PARAM == "300 mb Jet"
    assert p.roads.isChecked() is False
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
    click(win, "500 mb Vorticity")
    assert not win.bar.isHidden()
    assert win.bar.maximum() == 0, "a determinate bar parked at 0 reads as hung"
    assert "Drawing" in win.status.text()


def test_progress_lines_drive_the_bar(win):
    click(win, "500 mb Vorticity")
    log = win.calls[-1][2]
    log("PROGRESS 0.250 Fetching RAP 300 mb\n")
    assert win.bar.value() == 250
    # The commentary goes to the DETAIL line; the status line keeps the subject.
    assert "Fetching RAP" in win.detail.text()
    log("PROGRESS 0.800 Contouring isotachs\n")
    assert win.bar.value() == 800


def test_the_bar_ignores_everything_that_is_not_progress(win):
    click(win, "500 mb Vorticity")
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
    click(win, "500 mb Vorticity")
    assert not win.bar.isHidden()
    finish_it(win)
    assert win.bar.isHidden(), "the bar outlived the render"


def test_the_bar_sweeps_until_the_engine_has_something_to_say(win):
    """Busy, then real. Qt reads range (0, 0) as the indeterminate sweep."""
    click(win, "500 mb Vorticity")
    assert win.bar.maximum() == 0
    win.calls[-1][2]("PROGRESS 0.400 Fetching RAP\n")
    assert win.bar.maximum() == 1000 and win.bar.value() == 400


def test_waiting_behind_another_render_keeps_the_bar_alive(win):
    """You cannot cancel a render mid-flight, so a click while one is running
    waits. The bar used to wait at a dead 0 -- progress lines belong to the
    OTHER chart and are dropped -- for the length of a chart you are not even
    looking at."""
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")          # a prefetch job is now running
    running = win._active
    click(win, "500 mb Wind")                # jumps the queue, but must wait
    assert win._active is running, "the running render was not left alone"
    assert not win.bar.isHidden(), "the bar went away while we were waiting"
    assert win.bar.maximum() == 0, "a dead trough for the whole other render"
    assert "Waiting" in win.status.text()
    assert "500 mb Wind" in win.detail.text()


def test_progress_for_a_chart_you_did_not_ask_for_does_not_move_the_bar(win):
    """60% of a prefetch is not 60% of your wait."""
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
    click(win, "500 mb Wind")
    win.calls[-1][2]("PROGRESS 0.600 Fetching something else\n")
    assert win.bar.maximum() == 0, "someone else's progress took over the bar"


def test_a_cached_chart_shows_no_bar_at_all(win):
    """Instant is instant; a bar that flashes is worse than none."""
    click(win, "500 mb Vorticity")
    finish(win, "500 mb Vorticity")
    win._active = None
    click(win, "500 mb Vorticity")
    assert win.bar.isHidden()
    assert "cached" in win.status.text()


def test_the_status_line_survives_the_engine_talking(win):
    """Two lines, the way the boot window does it. Putting both on one label
    meant the first PROGRESS line erased the answer to "what am I even waiting
    for" -- ninety seconds of engine commentary with no subject."""
    click(win, "500 mb Vorticity")
    subject = win.status.text()
    assert "500 mb Vorticity" in subject
    win.calls[-1][2]("PROGRESS 0.250 Fetching RAP 300 mb\n")
    assert win.status.text() == subject, "the engine overwrote the subject"
    assert "25%" in win.detail.text() and "Fetching RAP" in win.detail.text()


def test_the_detail_line_names_the_sources_before_the_engine_speaks(win):
    """A long wait should say WHICH model and which box it is waiting on, not
    just spin -- the boot window's detail line, for one chart."""
    win.sector.setCurrentText("SPC: Southeast")
    forecast(win, 24, "HRRR")
    click(win, "300 mb RH")
    d = win.detail.text()
    assert "forecast_maps.py" in d and "rh300" in d
    assert "model hrrr" in d and "fhr 24" in d
    assert "sector se" in d


def test_roads_shows_in_the_sources_line_only_when_on(win):
    click(win, "500 mb Vorticity")
    assert "roads" not in win.detail.text()
    win.roads.setChecked(True)
    # Free the worker AFTER the toggle: flipping roads redraws what is on
    # screen, so it takes the worker itself, and the next click would then be
    # WAITING rather than dispatched -- and the detail line of a wait names
    # what you are waiting for, not an argv.
    win._active = None
    click(win, "500 mb Wind")
    assert "roads" in win.detail.text()


def test_the_detail_line_clears_with_the_bar(win):
    click(win, "500 mb Vorticity")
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
