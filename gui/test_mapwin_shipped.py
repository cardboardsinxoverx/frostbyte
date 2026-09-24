"""Browse as it ships: the Mesoanalysis panel with a launcher behind it.

WHY THIS FILE EXISTS. test_mapwin.py's `win` fixture replaces
MesoPanel._globe_click with a stand-in that draws a chart and queues prefetch.
Its hundred-odd chart, cache and queue tests therefore run the no-owner /
no-globe FALLBACK (warm_start's first-launch chart, Chart in Products with no
launcher). In the app a launcher owner is always there and Browse opens on
Global, so every parameter click goes to the globe, and that road went
unexercised. The tests here run it with nothing replaced on the panel.

WHAT IS REAL. The panel, untouched. The owner-side hooks it calls are the
launcher's own methods, taken unbound off WeatherLauncherApp and carried by a
small QWidget (see ShippedOwner): the product and frame lookups over a tmp
preview tree, the seed check, and the whole Chart in Products handoff. The
launcher itself is never built. It costs about 5 GB, and its Auto switches
start real chart subprocesses.

WHAT IS STUBBED. The web view and its page, which record every script the
panel hands them (see RecordingWebView). The owner's watch lane, which records
the ask and starts nothing. Everything that would start work is replaced by a
guard that records the call and fails the test: a chart render, a globe or
frame build, a launcher job, a Generate press, a lane, a QProcess, a
subprocess, a socket connect, or building WeatherLauncherApp. An exception
raised inside a Qt slot would abort the interpreter under PyQt6's default
hook, so the fixture installs one that keeps it and fails the test instead.

NOT PINNED HERE, ON PURPOSE. These shipped behaviors are known bugs that other
work is fixing. A test that pinned today's behavior would break when the fix
lands, so none is asserted either way:
  d7c7bddf  which button stays highlighted after a no-globe click
  c306d83f  whether Boxology/Roads re-send the payload or stop the loop
  f739bb1e  whether a Region/Sector change aims the camera (FB_AIM)
  c223bc48  swaps between pages whose baked <title>s differ
  bfbbdde3  the Prefetch and Temps switches
  59cf209a  the rail's label while a frame is building or refused
  7c171789  the wording of the Save and capture status lines
  1b50a42a  Chart in Products after an earlier sector, and GFS sectors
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
import inspect
import os
import socket
import subprocess
import sys
import time
from datetime import timedelta

# Qt first, at module scope, as in test_mapwin: the platform plugin is chosen
# before frostbyte_gui imports, and the QApplication exists before any widget.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                              # noqa: E402
from PyQt6.QtCore import QEvent, QProcess, pyqtSignal      # noqa: E402
from PyQt6.QtWidgets import (QApplication, QCheckBox,      # noqa: E402
                             QComboBox, QWidget)

import fb_mapwin                                           # noqa: E402
import fb_meso_global                                      # noqa: E402
import fb_paths                                            # noqa: E402
import frostbyte_gui                                       # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_W = frostbyte_gui.WeatherLauncherApp

# A baked page the way fb_web_assets writes one, cut to the part the panel
# reads: a viewer, then the fb-data payload. Every page here shares one viewer
# and carries no <title>, so a swap between two of them is the ordinary
# product switch (see c223bc48 in the module docstring for pages that differ).
_VIEWER = ("<!doctype html><html><head><meta charset='utf-8'>"
           "<script>function draw(){/* viewer v1 */}</script>")


def _page_html(name):
    blob = '{"meta":{"page":"%s"},"tiles":[]}' % name
    return (_VIEWER + fb_mapwin.MesoPanel._DATA_TAG + blob
            + "</script></head><body></body></html>")


class RecordingPage:
    """The page behind the stub view. Every runJavaScript call is kept in
    order. A call that wants a value back gets the answer registered for the
    first matching prefix, or None. It gets it synchronously, where QWebEngine
    would answer on a later turn of the event loop; nothing on these roads
    depends on the delay. The FB_LOAD probe answers True by default, so a
    loaded page arms the payload-swap road the way a current viewer does."""

    def __init__(self):
        self.scripts = []
        self._answers = [("typeof window.FB_LOAD", True)]

    def answer(self, prefix, value):
        self._answers.insert(0, (prefix, value))

    def runJavaScript(self, script, cb=None):
        self.scripts.append(script)
        if cb is not None:
            cb(next((v for p, v in self._answers if script.startswith(p)),
                    None))


class RecordingWebView(QWidget):
    """Stands in for the QWebEngineView the owner's _mapwin_web_view hands
    over: the navigation calls show_globe makes (kept as local paths), the
    page with its script log, and a real loadFinished signal. The pane
    waits on that signal, so a view without it would never arm the swap
    road. finish_load() is the page finishing its load."""
    loadFinished = pyqtSignal(bool)

    def __init__(self):
        super().__init__()
        self.urls = []
        self.reloads = 0
        self._page = RecordingPage()

    def page(self):
        return self._page

    def setUrl(self, url):
        self.urls.append(url.toLocalFile())

    def reload(self):
        self.reloads += 1

    def finish_load(self, ok=True):
        self.loadFinished.emit(ok)


class StubModelPage(QWidget):
    """The Products view's model page, cut down to what the handoff drives.
    ModelBrowser.show_analysis itself is pinned in test_codmodels_host; this
    records what it was asked and refuses a region the page has no row for,
    as the real one does."""

    def __init__(self, parent):
        super().__init__(parent)
        self.analysis = []
        self.refreshes = 0

    def show_analysis(self, label, status=""):
        if label not in _W._MAPWIN_REGION_ROW:
            return False
        self.analysis.append((label, status))
        return True

    def refresh(self, *_a, **_k):
        self.refreshes += 1


class ShippedOwner(QWidget):
    """The launcher as Browse sees it, without the launcher.

    The hooks named in _REAL_HOOKS are WeatherLauncherApp's own, unbound and
    carried here, so a test drives the code the app runs. The rest record
    (the watch lane, the tab jump, the flash, the capture composer) or refuse
    (every road that starts work; see _forbid). The analysis card holds just
    the Europe and CONUS rows the handoff tests arm, with the region map and
    the model page side by side, the map in front."""

    # Row catalogs, cut down. The real ones are built inside the launcher's
    # page setup (_analysis_groups is a closure there), so the labels are
    # taken from its _ANALYSIS_CMD rather than retyped.
    _GROUPS = {"Surface": ["Surface Analysis (MSLP)", "1000-500 mb Thickness"],
               "Upper Air": ["300 mb Wind Speed", "500 mb Relative Vorticity"]}
    # Tables _mapwin_in_products reads off `self`. This stub is not a subclass
    # of the launcher, so it has to carry them itself or the handoff dies in
    # its own except and reports "could not arm the Products page".
    _MAPWIN_REGION_ROW = _W._MAPWIN_REGION_ROW
    _MESO_MENU_ROWS = _W._MESO_MENU_ROWS
    _ANALYSIS_CMD = _W._ANALYSIS_CMD
    _ANALYSIS_DOMAIN_ROW = _W._ANALYSIS_DOMAIN_ROW

    def __init__(self, violations):
        super().__init__()
        self._violations = violations
        self.watch_asks = []
        self.tabs_gone_to = []
        self.flashed = []
        self.printed = []
        self.captured = []

        def combo(items):
            c = QComboBox(self)
            c.addItems(items)
            return c
        labels = [lab for grp in self._GROUPS.values() for lab in grp]
        for key in ("eu", "conus"):
            gattr, tattr, _run = _W._MESO_MENU_ROWS[key]
            setattr(self, gattr, combo(list(self._GROUPS)))
            setattr(self, tattr, combo(labels))
        self.conus_sector = combo(list(_W._CONUS_SECTORS))
        self.regional_boxology = QCheckBox(self)
        self.model_browser = StubModelPage(self)
        self._region_map_card = QWidget(self)
        self._show_model_browser(False)

    # --- recorded, not run -------------------------------------------------
    def saved_look(self):
        return "minimal"

    def set_saved_look(self, _value):
        pass

    def _analysis_groups(self, _code):
        return {k: list(v) for k, v in self._GROUPS.items()}

    def _goto_tab(self, name):
        self.tabs_gone_to.append(name)

    def _flash_widget(self, w, pulses=6):
        self.flashed.append(w)

    def _globe_watch_build(self, sub):
        """The real lane spawns a subprocess for a stale page. False back
        means fresh already, which is what a test's just-written page is."""
        self.watch_asks.append(sub)
        return False

    def globe_overlay_wake(self):
        pass

    def _keep_globe_print(self, bundle, label, where):
        self.printed.append((bundle, label, where))
        return "capture.png"

    def _keep_globe_capture(self, pixmap, label, where):
        self.captured.append((label, where))
        return "capture.png"

    # --- refused: Browse must not start any of these from these flows -------
    def _forbid(self, what):
        self._violations.append(what)
        raise AssertionError(f"Browse started work it must not: {what}")

    def _mapwin_global(self, subcommand, done, progress=None, log=None):
        self._forbid(f"a global globe build of {subcommand}")

    def _mapwin_globe_frame_build(self, subcommand, stamp, done):
        self._forbid(f"a time-rail frame build of {subcommand} @ {stamp}")

    def _mapwin_globe(self, *_a, **_k):
        self._forbid("a stitched globe build")

    def _mapwin_render(self, *_a, **_k):
        self._forbid("an in-process chart render")

    def _spawn_job(self, command, *_a, **_k):
        self._forbid(f"a launcher job {command}")

    def _open_globe_window(self, path):
        self._forbid(f"a separate globe window for {path}")


_REAL_HOOKS = (
    "_mapwin_globe_product_path", "_mapwin_globe_newest",
    "_mapwin_globe_frame_path", "_mapwin_globe_frame_list",
    "_globe_frame_is_archive", "is_seed_globe", "_is_preview_path",
    "_mapwin_script", "globe_overlay_json",
    "_mapwin_in_products", "_arm_analysis_row", "_meso_product_label",
    "_conus_sector_label", "_ensure_visible", "_show_model_browser",
    "_MAPWIN_REGION_ROW", "_MESO_MENU_ROWS", "_ANALYSIS_CMD",
    "_CONUS_SECTORS",
    # The handoff asks the row what it is drawing NOW: a United States
    # sector outside the CONUS box, or a polar row, answers differently
    # from the table of what the row can hold.
    "_analysis_row_groups", "_ana_is_polar", "_ana_polar_cmd",
    "_ana_polar_groups", "_ANA_POLAR_SCRIPT", "_FCST_POLAR_CMD",
)
for _name in _REAL_HOOKS:
    # getattr_static keeps a staticmethod a staticmethod.
    setattr(ShippedOwner, _name, inspect.getattr_static(_W, _name))
for _gattr, _tattr, _run in _W._MESO_MENU_ROWS.values():
    # Every row's Generate. The handoff arms a row; pressing it spends a
    # render, and that is the Products page's decision, never Browse's.
    setattr(ShippedOwner, _run,
            lambda self, _r=_run: self._forbid(f"{_r}: Generate was pressed"))


class Browse:
    """What the `browse` fixture hands a test: the panel, its owner, the
    recording web view and page, and the few moves every test makes."""

    def __init__(self, panel, owner, web, preview, output, violations,
                 slot_errors):
        self.panel, self.owner, self.web = panel, owner, web
        self.page = web.page()
        self.preview, self.output = preview, output
        self._violations, self._slot_errors = violations, slot_errors

    def bake(self, subcommand, when=None, kept=False, day="20260917",
             age_s=0):
        """Write a built page where the launcher files one and return its
        path: the live page (preview, or `kept` in the output tree), or with
        `when` the time-rail frame for that valid hour under fan/.
        `age_s` backdates it."""
        root = self.output if kept else self.preview
        d = os.path.join(root, "globe", day)
        if when is None:
            name = fb_meso_global.product_stem(subcommand)
        else:
            d = os.path.join(d, "fan")
            name = fb_meso_global.frame_stem(subcommand, when)
        os.makedirs(d, exist_ok=True)
        path = os.path.join(d, name + ".html")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_page_html(name))
        t = time.time() - age_s
        os.utime(path, (t, t))
        return path

    def button(self, label):
        for btns in self.panel.buttons.values():
            for b in btns:
                if b.text() == label:
                    return b
        raise AssertionError(f"no parameter button named {label!r}")

    def click(self, label):
        """A real click on a parameter button, through its signal."""
        btn = self.button(label)
        assert btn.isEnabled(), f"{label} is greyed out here"
        btn.click()
        self.check()
        return btn

    def land(self):
        """The boot landing, then the page finishing its load: the pane
        is up and the swap road is armed. The script log starts empty."""
        self.panel.land_on_globe()
        assert self.panel._showing_globe(), "nothing on disk to land on"
        self.web.finish_load(True)
        assert self.panel._globe_web_ready
        self.check()
        self.page.scripts.clear()

    def js(self, needle):
        return [s for s in self.page.scripts if needle in s]

    def check(self):
        """Fail now, in the test body, for anything a guard caught, even
        inside a slot."""
        bad = list(self._violations) + list(self._slot_errors)
        # Cleared as they are reported, so the teardown check does not
        # report the same call again as an error.
        self._violations.clear()
        self._slot_errors.clear()
        if bad:
            pytest.fail("; ".join(bad), pytrace=False)

    def assert_no_chart(self):
        """The fallback the `win` fixture exercises was not reached: nothing
        rendered, queued, cached or painted, and the chart gate stayed
        shut."""
        p = self.panel
        self.check()
        assert p._active is None and not p._queue, "a chart render was queued"
        assert not p._cache and p._page_widget is None, "a chart was drawn"
        assert not getattr(p, "_user_clicked", False), \
            "the chart gate opened on the shipped path"


@pytest.fixture
def browse(tmp_path, monkeypatch):
    """Browse as shipped: a MesoPanel with NO _globe_click override, a
    ShippedOwner behind it, and a RecordingWebView as its globe pane.

    Reusable for any Browse test that wants the globe road. The panel is
    fresh and on Global, and nothing is on screen until the test bakes a page
    (browse.bake) and lands it (browse.land) or clicks a product
    (browse.click). browse.page.scripts is every script the panel handed the
    page, and browse.web.urls every navigation. The launcher's lookups read a
    tmp preview tree, a tmp output tree and an empty seed folder, so only
    pages the test bakes exist.

    Offline and inert by construction. A chart render, a globe or frame
    build, a launcher job, a Generate press, a lane, a QProcess, a
    subprocess, a socket connect or building WeatherLauncherApp is recorded
    and fails the test (browse.check, called by click and land and again at
    teardown). No Auto, pre-build or watch switch is touched."""
    violations, slot_errors = [], []

    def forbid(what):
        def _refuse(*_a, **_k):
            violations.append(what)
            raise AssertionError(f"Browse started work it must not: {what}")
        return _refuse

    monkeypatch.setattr(_W, "__init__", forbid("built WeatherLauncherApp"))
    monkeypatch.setattr(frostbyte_gui, "_start_lane", forbid("a launcher lane"))
    try:
        import fb_limits
        monkeypatch.setattr(fb_limits, "start_lane", forbid("a launcher lane"))
    except ImportError:
        pass
    monkeypatch.setattr(QProcess, "start", forbid("a QProcess"))
    monkeypatch.setattr(QProcess, "startDetached", forbid("a QProcess"))
    monkeypatch.setattr(subprocess.Popen, "__init__", forbid("a subprocess"))
    monkeypatch.setattr(os, "system", forbid("a shell command"))
    monkeypatch.setattr(socket.socket, "connect", forbid("a network connect"))
    monkeypatch.setattr(socket.socket, "connect_ex",
                        forbid("a network connect"))
    # PyQt6 aborts the process on an exception escaping a slot unless
    # sys.excepthook has been replaced. Replaced, the exception is kept and
    # the test fails instead of the whole run dying.
    monkeypatch.setattr(sys, "excepthook",
                        lambda t, v, _tb: slot_errors.append(
                            f"{t.__name__} in a Qt slot: {v}"))

    preview = str(tmp_path / "preview")
    output = str(tmp_path / "output")
    seed = tmp_path / "seed" / "globe"
    seed.mkdir(parents=True)
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", preview)
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", output)
    monkeypatch.setattr(frostbyte_gui, "SEED_GLOBE_DIR", str(seed))

    owner = ShippedOwner(violations)
    web = RecordingWebView()
    # The real hook builds a QWebEngineView on the shared profile.
    owner._mapwin_web_view = lambda: web
    panel = fb_mapwin.MesoPanel(owner, owner._mapwin_script,
                                forbid("a chart render"))
    b = Browse(panel, owner, web, preview, output, violations, slot_errors)
    try:
        yield b
        b.check()
    finally:
        for t in (getattr(panel, "_detail_timer", None),
                  panel._globe_play_timer):
            if t is not None:
                t.stop()
        owner.deleteLater()
        QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


# ---------------------------------------------------------------------------
# A click lands on the globe
# ---------------------------------------------------------------------------
def test_browse_opens_on_global_with_the_jet_highlighted(browse):
    """The state every test below starts from, and the app's first screen:
    Global, 300 mb Wind Speed, nothing on screen yet and nothing started."""
    p = browse.panel
    assert p._region() == "Global"
    assert p._checked().text() == fb_mapwin.DEFAULT_PARAM
    assert not p._showing_globe() and browse.web.urls == []
    browse.assert_no_chart()


def test_a_globe_product_click_shows_its_newest_build_and_draws_no_chart(
        browse):
    """The click as shipped. The owner's product lookup picks the newest
    build of THAT product, whether a preview or a copy kept in the output
    tree, and the pane loads it. No chart render, no prefetch queue, and
    the chart gate stays shut: the road test_mapwin's `win` fixture stands
    in for cannot be reached from here. The watch lane is asked to freshen
    the product now on screen."""
    browse.bake("vort500", kept=True, day="20260915", age_s=7200)
    newest = browse.bake("vort500", age_s=60)
    browse.bake("mslp")                      # newer, but another product
    btn = browse.click("500 mb Relative Vorticity")
    p = browse.panel
    assert browse.web.urls == [newest], \
        "the click did not load the product's newest build"
    assert p._showing_globe() and p._globe_path == newest and p._globe_hold
    assert p._checked() is btn
    assert browse.owner.watch_asks == ["vort500"]
    assert "500 mb Relative Vorticity" in p.status.text()
    browse.assert_no_chart()


def test_a_product_switch_on_a_loaded_page_swaps_the_payload_in_place(browse):
    """Once the landed page has loaded and answers to window.FB_LOAD, a
    click on another product hands the new payload to that page and never
    navigates. The camera survives the switch, and the page load is paid once
    per pane. The panel's switches are pushed again after the swap, so the
    new product keeps Boxology, Isotherms and Roads where they were."""
    jet = browse.bake("wind300")
    vort = browse.bake("vort500")
    browse.land()
    assert browse.web.urls == [jet], "the landing ignored the checked product"
    browse.click("500 mb Relative Vorticity")
    assert browse.web.urls == [jet] and browse.web.reloads == 0, \
        "a product switch navigated instead of swapping"
    loads = browse.js("window.FB_LOAD(")
    assert len(loads) == 1 and '"page":"global_vort500"' in loads[0]
    assert browse.panel._globe_path == vort
    after = " ".join(browse.page.scripts[
        browse.page.scripts.index(loads[0]) + 1:])
    for pushed in ("FB_BOX(false)", "FB_LAYER('iso', true)",
                   "FB_LAYER('roads', false)", "FB_LAYER('gauges', false)"):
        assert pushed in after, f"{pushed} was not pushed after the swap"
    browse.assert_no_chart()


def test_a_click_with_nothing_built_asks_the_global_builder_not_the_chart_queue(
        browse, monkeypatch):
    """A product with no page on disk and no shipped seed. The click asks
    the launcher's global builder, one blend held off the chart queue. A
    second click while it runs waits instead of starting another blend on
    the one engine, and the queue is released when the blend reports back,
    even when it failed."""
    asked = []
    monkeypatch.setattr(browse.owner, "_mapwin_global",
                        lambda sub, done, progress=None, log=None:
                        asked.append((sub, done)))
    p = browse.panel
    browse.click("500 mb Relative Vorticity")
    assert [sub for sub, _done in asked] == ["vort500"]
    assert p._globe_busy and not p.globe_world_btn.isEnabled()
    browse.click("300 mb Wind Speed")
    assert len(asked) == 1, "a second blend started beside the first"
    browse.assert_no_chart()
    asked[0][1]("", "upstream gone")
    assert not p._globe_busy and p.globe_world_btn.isEnabled()
    assert browse.web.urls == []
    browse.assert_no_chart()


def test_a_product_with_no_globe_form_leaves_the_globe_and_draws_no_chart(
        browse):
    """A product with no globe form must not draw a flat chart over the
    earth (the fallback the `win` fixture runs), and must not touch the
    page on screen. The status line sends the reader to the Products page.

    The Mideast dust gate is the product that fits that description now.
    The shear ladder did until 2026-09-17 -- and that was the bug: every
    Wind Shear button bounced exactly like this, on every region, over
    data the globe could have built the whole time."""
    p = browse.panel
    p.region.setCurrentText("Middle East")     # nothing up yet: starts nothing
    jet = browse.bake("wind300")
    browse.land()
    browse.click("Dust / Shamal")
    assert browse.web.urls == [jet] and browse.web.reloads == 0
    assert not browse.js("window.FB_LOAD("), "the page was handed a payload"
    assert p._showing_globe() and p._globe_path == jet
    assert "Products" in p.status.text()
    assert browse.owner.watch_asks == []
    browse.assert_no_chart()


# ---------------------------------------------------------------------------
# Controls that act on the globe on screen
# ---------------------------------------------------------------------------
def test_a_region_or_sector_change_under_the_globe_draws_no_chart(browse):
    """Under the `win` fixture a region change renders a chart. As shipped
    the globe stays the view with the same product page, and nothing
    navigates or renders."""
    p = browse.panel
    jet = browse.bake("wind300")
    browse.land()
    p.region.setCurrentText("Europe")
    browse.check()
    p.region.setCurrentText("United States")
    p.sector.setCurrentText("Southern Plains")
    browse.check()
    assert browse.web.urls == [jet] and browse.web.reloads == 0
    assert p._showing_globe() and p._globe_path == jet
    browse.assert_no_chart()


def test_boxology_and_roads_reach_the_globe_and_draw_no_chart(browse):
    """Both switches are chart inputs as well (key_for, build_command), and
    under the `win` fixture a toggle re-renders a chart. As shipped, with a
    thickness globe up, each toggle reaches the page as its own layer switch
    and nothing is rendered, queued or navigated."""
    p = browse.panel
    jet = browse.bake("wind300")
    thick = browse.bake("thickness")
    browse.land()
    browse.click("1000-500 mb Thickness")
    browse.page.scripts.clear()
    p.boxology.setChecked(True)
    browse.check()
    assert browse.js("FB_BOX(true)"), "Boxology never reached the page"
    p.roads.setChecked(True)
    browse.check()
    assert browse.js("FB_LAYER('roads', true)"), "Roads never reached the page"
    assert browse.web.urls == [jet] and browse.web.reloads == 0
    assert p._showing_globe() and p._globe_path == thick
    browse.assert_no_chart()


def test_a_parked_rail_keeps_its_hour_across_a_product_click_and_now_goes_home(
        browse, monkeypatch):
    """Stepped an hour back on the 300 mb chart, a click on 500 mb Relative Vorticity
    shows vorticity at THAT hour, not now. The frame comes off disk through
    the owner's archive lookup, and a frame on disk starts no build. The
    live watch lane is not asked about a past hour. ⦿ Now goes back to the
    live vorticity page."""
    p = browse.panel
    browse.bake("wind300")
    live_vort = browse.bake("vort500")
    browse.land()
    # The top of the hour, held still, so the frames baked below are the
    # ones the rail asks for even if the clock turns an hour mid-test.
    base = p._globe_base_hour()
    monkeypatch.setattr(p, "_globe_base_hour", lambda: base)
    target = base - timedelta(hours=1)
    jet_frame = browse.bake("wind300", when=target)
    vort_frame = browse.bake("vort500", when=target)

    p.globe_time_back.click()
    browse.check()
    assert p._globe_when == target and p._globe_path == jet_frame

    browse.click("500 mb Relative Vorticity")
    assert p._globe_when == target, "a product click snapped the rail to now"
    assert p._globe_path == vort_frame, \
        "the click showed another hour than the one the rail is parked on"
    loads = browse.js("window.FB_LOAD(")
    assert loads and '"page":"%s"' % os.path.basename(vort_frame)[:-5] \
        in loads[-1], "the parked hour's frame never reached the page"
    assert browse.owner.watch_asks == []

    p.globe_time_now.click()
    browse.check()
    assert p._globe_when is None and p._globe_path == live_vort
    assert browse.owner.watch_asks == ["vort500"]
    assert len(browse.web.urls) == 1, "the rail navigated instead of swapping"
    browse.assert_no_chart()


# ---------------------------------------------------------------------------
# 🗺 Chart in Products: the handoff, through the launcher's own method
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("region, sector, row, sector_label", [
    ("Europe", None, "eu", None),
    ("United States", "Midwest", "conus", "Midwest"),
])
def test_chart_in_products_arms_the_row_and_fronts_the_model_page(
        browse, region, sector, row, sector_label):
    """The button runs the launcher's real _mapwin_in_products. It sets the
    region's analysis row to the product on the globe, with the SPC sector
    on CONUS, and flashes it. Since adf5a99 it also puts the model page in
    front of the region map on that region's Analysis side, with Browse's
    own sentence. That row sits in the column the model page hides, and the
    Generate on screen is the page's. It presses no Generate, draws nothing
    in Browse, leaves the globe as it was, and stops a running loop, because
    a chart ask outranks it."""
    p, o = browse.panel, browse.owner
    p.region.setCurrentText(region)            # nothing up yet: starts nothing
    if sector:
        p.sector.setCurrentText(sector)
    browse.bake("wind300")
    vort = browse.bake("vort500")
    browse.land()
    browse.click("500 mb Relative Vorticity")
    p.globe_time_play.click()
    browse.check()
    assert p._globe_playing
    urls = list(browse.web.urls)
    browse.page.scripts.clear()

    p.chart_btn.click()
    browse.check()

    gattr, tattr, _run = _W._MESO_MENU_ROWS[row]
    assert o.tabs_gone_to == ["Regional Maps"]
    assert getattr(o, gattr).currentText() == "Upper Air"
    assert getattr(o, tattr).currentText() == "500 mb Relative Vorticity"
    assert o.flashed == [getattr(o, tattr)]
    if sector_label:
        assert o.conus_sector.currentText() == sector_label
    mb = o.model_browser
    assert [lab for lab, _said in mb.analysis] == [region], \
        "the model page was not put on the armed region's analysis"
    said = mb.analysis[0][1]
    assert "500 mb Relative Vorticity" in said
    assert p.status.text().endswith(" " + said), \
        "Browse and the model page say different things"
    assert mb.isVisibleTo(o) and o._mb_on_page, \
        "the model page is not in front"
    assert not o._region_map_card.isVisibleTo(o)
    assert not p._globe_playing, "the loop kept running under the handoff"
    assert p._showing_globe() and p._globe_path == vort
    assert browse.web.urls == urls and not browse.page.scripts, \
        "the handoff touched the globe"
    browse.assert_no_chart()


def test_chart_in_products_carries_boxology_from_a_thickness_globe(browse):
    """Evan, 2026-09-16: "make chart in products carry it". Boxology is part
    of what a thickness globe shows, so the handoff sets the Products page's
    twin switch to match and says so, on Browse and on the model page."""
    p, o = browse.panel, browse.owner
    p.region.setCurrentText("Europe")
    p.boxology.setChecked(True)                # nothing up yet: starts nothing
    browse.bake("wind300")
    browse.bake("thickness")
    browse.land()
    browse.click("1000-500 mb Thickness")
    assert not o.regional_boxology.isChecked()
    p.chart_btn.click()
    browse.check()
    assert o.eu_map_group.currentText() == "Surface"
    assert o.eu_map_type.currentText() == "1000-500 mb Thickness"
    assert o.regional_boxology.isChecked()
    assert [lab for lab, _said in o.model_browser.analysis] == ["Europe"], \
        "the model page was not put on the armed region's analysis"
    said = o.model_browser.analysis[0][1]
    assert "Boxology on" in said and p.status.text().endswith(" " + said)
    browse.assert_no_chart()


# ---------------------------------------------------------------------------
# What leaves Browse
# ---------------------------------------------------------------------------
def test_save_and_capture_print_the_globe_under_the_product_on_it(browse):
    """Minimal 💾 Save and right-click Capture this view both print the page
    (window.FB_PRINT) and hand the frame to the launcher's composer. The
    label is the product on the globe, and nothing re-renders or queues a
    launcher job."""
    p, o = browse.panel, browse.owner
    browse.bake("wind300")
    vort = browse.bake("vort500")
    browse.land()
    browse.click("500 mb Relative Vorticity")
    assert p._showing_globe() and p._globe_path == vort, \
        "the label below would name a product that is not on screen"
    browse.page.answer("window.FB_PRINT",
                       '{"png": "data:image/png;base64,AAAA", "keys": []}')
    assert not hasattr(p, "saved_look"), "this view saves minimal, always"
    p.save_btn.click()
    browse.check()
    assert p.capture_view()
    browse.check()
    assert [label for _b, label, _w in o.printed] == \
        ["500 mb Relative Vorticity", "500 mb Relative Vorticity — globe view"]
    assert all(b["png"].startswith("data:image/png") for b, _l, _w in o.printed)
    assert o.captured == [], "the raw fallback ran though the print answered"
    browse.assert_no_chart()
