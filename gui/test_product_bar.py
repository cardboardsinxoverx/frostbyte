"""One vocabulary for the product surfaces.

WHAT THIS IS ABOUT. Six places in the launcher show a finished product -- the
product window, the Space & Astro pages, the Satellite & Radar globe, the
storm globe, the HTML viewer windows, the loop player -- and each grew its own
bar. Counted up, "put this in my output folder" was spelled five ways, "build
it again" two, three surfaces offered no save at all and two no way to
enlarge. None of it was a mistake anyone made; each bar was right when it was
written and none of them could see the others.

A reader does see them, one after another. A control that changes its name
between two panes reads as a different control, and a missing one reads as
"this cannot be kept" -- which was not true of any of them.

So the three standard controls live in ProductBar, the enlarge/put-back dance
lives in PopsOut, and "promote this out of the preview scratch" lives in
keep_to_output. These tests hold the surfaces to using them, because the way
this drifts back is not a bad decision -- it is one more surface, written by
someone who could not see the other six, spelling it its own way.

WHAT IS DELIBERATELY NOT UNIFORM, so a later reader does not "fix" it:

  * The loop player's "Save loop" is gone (it baked the frames into a web
    page and then opened that page, which is the loop the reader was already
    scrubbing). The "🌐 Save" spelling stays allowed below: a surface that
    writes a PAGE rather than copying a file is a different artifact, and a
    shared word there would be two things under one name.
  * The product window keeps Save this AND Save all, because it has a deck.
    Both are in the family.
  * The Satellite & Radar globe's Save is not a file copy: its page carries
    no weather (the imagery is pushed in from Qt), so a copy would save an
    empty globe. Its Save opens a menu instead of acting on one click --
    Screenshot (a PNG of what is on screen, the family's usual Save), or a
    proper render, still or looping, off the flat picker's own rail dials --
    folding in what used to be a separate ⤓ Generate button beside it.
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

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                                  # noqa: E402

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtWidgets import (QApplication, QHBoxLayout,        # noqa: E402
                             QLabel, QVBoxLayout, QWidget)

app = QApplication.instance() or QApplication(["frostbyte-tests"])


# ---------------------------------------------------------------------------
# The bar
# ---------------------------------------------------------------------------
def _bar(**kw):
    host = QWidget()
    lay = QHBoxLayout(host)
    return host, G.ProductBar(lay, **kw)


def test_a_surface_gets_only_the_buttons_it_asked_for():
    """Omitting a callback omits the button. An HTML viewer IS its own window
    already, so an Enlarge there would do nothing, and a dead control is
    worse than no control."""
    _h, bar = _bar(on_save=lambda: None)
    assert bar.save is not None
    assert bar.now is None and bar.enlarge is None


def test_the_three_come_out_in_the_same_order_every_time():
    """The reader's hand learns one place. Whatever the surface put in the
    layout first stays on the left; these three land at the right-hand end,
    Now then Save then Enlarge."""
    host = QWidget()
    lay = QHBoxLayout(host)
    mine = QLabel("the surface's own control")
    lay.addWidget(mine)
    bar = G.ProductBar(lay, on_now=lambda: None, on_save=lambda: None,
                       on_enlarge=lambda: None)
    order = [lay.itemAt(i).widget() for i in range(lay.count())]
    order = [w for w in order if w is not None]
    assert order == [mine, bar.now, bar.save, bar.enlarge], order


def test_save_says_when_there_is_nothing_left_to_save():
    """A page opened FROM the output tree, or one just copied there, has
    nothing left to save -- and a live button offering to save it again
    implies it is at risk when it is not."""
    _h, bar = _bar(on_save=lambda: None)
    bar.set_saved(False, True)
    assert bar.save.text() == G.ProductBar.SAVE and bar.save.isEnabled()
    bar.set_saved(True)
    assert bar.save.text() == G.ProductBar.SAVED
    assert not bar.save.isEnabled()
    # and before anything has been built at all
    bar.set_saved(False, False)
    assert bar.save.text() == G.ProductBar.SAVE
    assert not bar.save.isEnabled()


def test_enlarge_and_put_back_are_one_button():
    """One idea, so one control: a reader who pressed it knows what pressing
    it again will do."""
    _h, bar = _bar(on_enlarge=lambda: None)
    assert bar.enlarge.text() == G.ProductBar.ENLARGE
    bar.set_enlarged(True)
    assert bar.enlarge.text() == G.ProductBar.PUT_BACK
    bar.set_enlarged(False)
    assert bar.enlarge.text() == G.ProductBar.ENLARGE


def test_every_tooltip_says_what_the_button_is_before_what_it_does_here():
    """The surface supplies behaviour and a sentence about itself; the bar
    supplies the wording. A surface that could spell its own label is a
    surface that will eventually spell it differently."""
    _h, bar = _bar(on_now=lambda: None, on_save=lambda: None,
                   on_enlarge=lambda: None,
                   now_tip="Only on Tuesdays.", save_tip="Each page alone.")
    assert bar.now.toolTip().startswith(G.ProductBar.NOW_TIP)
    assert bar.now.toolTip().endswith("Only on Tuesdays.")
    assert bar.save.toolTip().startswith(G.ProductBar.SAVE_TIP)
    # a surface with nothing of its own to add still gets the shared half
    assert bar.enlarge.toolTip() == G.ProductBar.ENLARGE_TIP


def test_the_shared_save_tooltip_names_the_sweep():
    """The whole point of Save is that the alternative is the 3-day sweep,
    and the button is the only place that is ever said."""
    assert str(G.PREVIEW_KEEP_DAYS) in G.ProductBar.SAVE_TIP
    assert "output folder" in G.ProductBar.SAVE_TIP


# ---------------------------------------------------------------------------
# Enlarge / Put back
# ---------------------------------------------------------------------------
class _Panel(QWidget, G.PopsOut):
    def __init__(self):
        super().__init__()
        lay = QHBoxLayout(self)
        self._bar = G.ProductBar(lay, on_enlarge=self.toggle_popout)
        self.popped = []

    def _pop_title(self):
        return "The test panel"

    def _on_popped(self, out):
        self.popped.append(out)


def _slot():
    """A panel sitting in a tab's map slot, with a neighbour either side so
    the index it comes back to is worth asserting."""
    host = QWidget()
    lay = QVBoxLayout(host)
    lay.addWidget(QLabel("above"))
    panel = _Panel()
    lay.addWidget(panel, 3)
    lay.addWidget(QLabel("below"))
    return host, lay, panel


def test_a_panel_pops_out_and_leaves_a_placeholder():
    """It is never rebuilt -- the loaded page, the camera and any build in
    flight live on the widget -- so what goes in the slot is a label saying
    where it went."""
    host, lay, panel = _slot()
    assert not panel.popped_out
    panel.toggle_popout()
    assert panel.popped_out
    assert panel.parentWidget() is not host
    stub = lay.itemAt(1).widget()
    assert isinstance(stub, QLabel)
    assert "The test panel" in stub.text()
    assert "Put back" in stub.text()
    panel.put_back()


def test_it_comes_back_to_the_slot_it_came_from():
    """Including the stretch: a panel that returns to the right index with
    the wrong stretch is a pane that quietly changes size."""
    host, lay, panel = _slot()
    panel.pop_out()
    panel.put_back()
    assert not panel.popped_out
    assert lay.indexOf(panel) == 1
    assert lay.stretch(1) == 3
    assert lay.count() == 3, "the placeholder outlived the trip"


def test_the_button_and_the_host_both_hear_about_it():
    """The bar relabels itself and the host gets to re-sync whatever else
    depends on it (a window title, say)."""
    _host, _lay, panel = _slot()
    panel.pop_out()
    assert panel._bar.enlarge.text() == G.ProductBar.PUT_BACK
    assert panel.popped is not None and panel.popped[-1] is True
    panel.put_back()
    assert panel._bar.enlarge.text() == G.ProductBar.ENLARGE
    assert panel.popped[-1] is False


def test_popping_an_unembedded_panel_is_not_an_error():
    """A panel that was never put in a slot (no WebEngine, no rail host)
    still has to answer the button -- as the standalone window it would
    otherwise have been."""
    panel = _Panel()
    panel.pop_out()
    assert not panel.popped_out, "there was no slot to remember"
    panel.put_back()                       # and this is a no-op, not a crash


# ---------------------------------------------------------------------------
# Promoting one out of the scratch
# ---------------------------------------------------------------------------
class _Owner:
    def __init__(self, dst=None, boom=None):
        self.dst, self.boom, self.asked = dst, boom, []

    def _keep_preview(self, path):
        self.asked.append(path)
        if self.boom:
            raise RuntimeError(self.boom)
        return self.dst


def test_a_save_names_the_folder_it_landed_in():
    """Not a flourish. A save whose only feedback is a greyed button leaves
    the reader hunting the output tree for a file they are not certain was
    written -- which every surface that grew its own save discovered
    separately."""
    said = []
    owner = _Owner(dst=os.path.join("out", "globe", "20260910", "g.html"))
    got = G.keep_to_output(owner, "scratch/g.html", said.append)
    assert got == owner.dst
    assert said and said[-1].startswith("saved · ")
    assert os.path.join("out", "globe", "20260910") in said[-1]


def test_a_failed_save_is_a_sentence_and_not_a_traceback():
    said = []
    owner = _Owner(boom="the disk is full")
    assert G.keep_to_output(owner, "scratch/g.html", said.append) is None
    assert said and "could not save" in said[-1]
    assert "the disk is full" in said[-1]


def test_nothing_to_keep_is_declined_quietly():
    """No page built yet, or a host that cannot keep anything: the button may
    be pressed anyway, and it must not say something went wrong."""
    said = []
    assert G.keep_to_output(_Owner(dst="x"), None, said.append) is None
    assert G.keep_to_output(None, "scratch/g.html", said.append) is None
    assert G.keep_to_output(object(), "scratch/g.html", said.append) is None
    assert said == []


# ---------------------------------------------------------------------------
# And the surfaces themselves
# ---------------------------------------------------------------------------
# The classes that SHOW A FINISHED PRODUCT. Named rather than detected,
# because the whole failure mode is a seventh surface arriving, and a list
# somebody has to add to is a list somebody has to think about.
SURFACES = ("HtmlWindow", "StormGlobeWindow", "SpaceViewPanel",
            "SatRadGlobePanel", "ProductWindow", "AnimPlayer")


def _surface_source():
    """The bodies of those classes, joined. Read out of the file rather than
    off a running launcher: most of these need a QWebEngineView and a whole
    launcher to exist at all, and this is a question about the words."""
    import inspect
    return "\n".join(inspect.getsource(getattr(G, n)) for n in SURFACES)


def test_no_surface_spells_the_standard_controls_for_itself():
    """The drift, caught at its source. A surface that writes its own
    "Save to output folder", or its own "Refresh" for what everything else
    calls Now, is one that has stopped agreeing with the other five -- and
    it happens one surface at a time, each of them reasonably."""
    body = _surface_source()
    for gone in ('"\U0001f4be Save to output folder"',
                 '"↻ Refresh"', '"\\u21bb Refresh"',
                 '"⧉ Enlarge"', '"\\u29c9 Enlarge"',
                 '"⧉ Put back"', '"\\u29c9 Put back"'):
        assert gone not in body, (
            "a product surface is spelling %s for itself again" % gone)


def test_the_loop_player_does_not_export_the_loop_it_is_playing():
    """Evan, 2026-09-20: "its redundant and takes a couple of minutes to open
    a new window of what youre already looking at". 🌐 Save loop baked the
    frames into a self-contained page and then OPENED it -- minutes of
    encoding to put a second player in front of someone using the first. The
    frames are already on disk; 💾 Save on the bar above keeps the folder."""
    import inspect
    body = inspect.getsource(G.AnimPlayer)
    assert "Save loop" not in body, "the loop player grew its page export back"
    assert "fb_loop_web" not in body


def test_every_save_on_a_product_surface_is_in_the_family():
    """A surface that writes a PAGE rather than copying a file is allowed to
    say so (🌐 rather than 💾) -- it is a different artifact -- but it still
    has to READ as a save, and nothing on these surfaces may not.

    (The Guides tab's "Save a copy to read anywhere" is deliberately outside
    this: it exports the Weather School to a portable file and has nothing to
    do with the output tree.)"""
    import re
    labels = set(re.findall(r'(?:QPushButton|_btn)\(\s*f?"([^"]*Save[^"]*)"',
                            _surface_source()))
    assert labels, "the scan found no Save at all, so it is testing nothing"
    for lab in labels:
        assert lab.startswith("💾 Save") or lab.startswith("🌐 Save"), lab


def test_the_web_surfaces_use_the_shared_bar():
    """Named one by one on purpose: a new surface added later is not caught
    by this, and the point of listing them is that adding one is the moment
    to ask whether it should be here at all."""
    for cls in (G.HtmlWindow, G.StormGlobeWindow, G.SpaceViewPanel,
                G.SatRadGlobePanel):
        import inspect
        assert "ProductBar(" in inspect.getsource(cls), cls.__name__


def test_the_panels_that_can_pop_out_share_one_implementation():
    """It was written twice, line for line, before it was written once."""
    assert issubclass(G.SpaceViewPanel, G.PopsOut)
    assert issubclass(G.StormGlobeWindow, G.PopsOut)
    for cls in (G.SpaceViewPanel, G.StormGlobeWindow):
        import inspect
        src = inspect.getsource(cls)
        assert "def pop_out" not in src, cls.__name__
        assert "def put_back" not in src, cls.__name__


def test_closing_the_enlarged_window_is_a_way_home():
    """The window's ✕ must put the panel back. PopsOut cannot supply that
    itself -- it is mixed in AFTER QWidget, whose closeEvent wins -- so each
    panel carries its own. The Satellite & Radar globe had none: ✕ hid it
    still popped out, taking its ⧉ Put back with it, and the tab kept the
    placeholder for good (Evan, 2026-09-25)."""
    panels = [c for c in vars(G).values()
              if isinstance(c, type) and issubclass(c, G.PopsOut)
              and c is not G.PopsOut]
    assert G.SatRadGlobePanel in panels
    for cls in panels:
        assert cls.closeEvent is not QWidget.closeEvent, cls.__name__


# ---------------------------------------------------------------------------
# Pressing Save, the way a reader does
#
# A grep stood here. It asked whether the storm globe's source said
# "on_save=self._keep_clicked" and "keep_to_output(", and on 2026-09-10 it did
# -- in a line that passed `self.status.setText` to a window whose label is
# `_status`. The argument is evaluated before keep_to_output runs, so every
# Save click raised AttributeError for six days while that grep and every
# storm globe test stayed green (d3fd13e fixed the line and added no test).
# Only running that line could have caught it, so these press the button:
# through its own signal, which also proves Save is wired to the handler, on
# a real surface with no launcher behind it.
# ---------------------------------------------------------------------------
class _Printer(_Owner):
    """The launcher's half of a composed print: `_keep_globe_print` is what
    the surfaces hand a bundle to, and it docks what it filed itself."""
    _is_preview_path = staticmethod(G.WeatherLauncherApp._is_preview_path)

    def __init__(self, dst=None):
        super().__init__()
        self.prints = []
        self.routed = []
        self._dst = dst

    def _keep_globe_print(self, bundle, label, where):
        self.prints.append((bundle, label, where))
        if self._dst:
            self.routed.append(([self._dst], f"{label} — {where}"))
        return self._dst

    def _route_preview_batch(self, paths, label=None):
        self.routed.append((list(paths), label))


class _Keeper(_Owner):
    """The launcher's half of a keep, without the launcher. `_keep_preview`
    records what it was handed and reports where a copy would have gone;
    `_is_preview_path` is the launcher's real check. Every page pressed below
    sits in the test's own preview tree, so whichever of the two the keep road
    asks, the page is one the launcher would agree is still a preview."""
    _is_preview_path = staticmethod(G.WeatherLauncherApp._is_preview_path)


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    """A preview tree of the test's own."""
    prev = tmp_path / "preview"
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(prev))
    return prev


@pytest.fixture
def press(monkeypatch):
    """Click a button through its signal, and fail with whatever the slot
    raised.

    PyQt hands an exception raised inside a slot to sys.excepthook, and with
    the default hook installed it aborts the process -- which reads as a
    crashed session rather than a failed test. So the hook is swapped for a
    list for the length of the test, and the list is the verdict."""
    import sys
    import traceback
    raised = []
    monkeypatch.setattr(sys, "excepthook", lambda *exc: raised.append(exc))

    def _press(button):
        assert button.isEnabled(), "Save was not offered, so it cannot be pressed"
        del raised[:]
        button.click()
        if raised:
            pytest.fail("pressing Save raised:\n"
                        + "".join(traceback.format_exception(*raised[0])))
    return _press


def _said(widget):
    """Every label on the surface. The status line is read the way the reader
    reads it rather than by the attribute that holds it, because the name of
    that attribute is exactly what the bug got wrong."""
    return [lab.text() for lab in widget.findChildren(QLabel)]


def _gone(widget):
    """Close the surface and really delete it. deleteLater alone does nothing
    here: pytest never runs the event loop that delivers DeferredDelete, so the
    web view and its page would live until the interpreter tears down."""
    from PyQt6.QtCore import QCoreApplication, QEvent
    widget.close()
    widget.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def _storm_globe(scratch, owner):
    page = scratch / "globe" / "20260910" / "storm_globe.html"
    page.parent.mkdir(parents=True)
    page.write_text("<html>storms</html>", encoding="utf-8")
    win = G.StormGlobeWindow()             # no parent, so no launcher
    win._owner = owner
    win._path = str(page)
    win._sync_keep()
    return win, str(page)


class _Capturer(_Owner):
    """The launcher's half of the storm globe's capture. `_keep_globe_capture`
    is what the window calls with the pixels; it records the call and reports
    where the picture would have landed."""
    _is_preview_path = staticmethod(G.WeatherLauncherApp._is_preview_path)

    def __init__(self, dst=None, boom=None):
        super().__init__()
        self.shots = []
        self.routed = []
        self._dst = dst
        self._boom = boom

    def _keep_globe_capture(self, pixmap, label, where, product=None):
        self.shots.append((pixmap, label, where, product))
        if self._boom:
            raise RuntimeError(self._boom)
        # The real keeper docks what it filed, and it is the ONLY thing that
        # docks it -- a window that routed as well put the one screenshot on
        # the deck twice. The stub keeps that shape so the count can be read.
        if self._dst:
            self._route_preview_batch([self._dst], f"{label} — {where}")
        return self._dst

    def _route_preview_batch(self, paths, label=None):
        self.routed.append((list(paths), label))


# A real 1x1 PNG, as a data: URL -- what the page's exporter hands back. It
# has to DECODE: the window falls through to grabbing the widget when it does
# not, and an offscreen grab comes back blank. Written out rather than built
# with QPixmap.save(), which dumps core under the offscreen platform here.
_PNG_1PX = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAE"
    "hQGAhKmMIQAAAABJRU5ErkJggg==")


def _shoot(win, png=_PNG_1PX, title="Tropical Systems", sub="0900Z"):
    """Press Save the way a reader does, with the page answering the way a
    baked globe does. The capture is a round trip through runJavaScript, so
    the fake page hands the callback its JSON in the same turn."""
    import json as _json
    answer = _json.dumps({"png": png, "title": title, "sub": sub})
    # The real page stays in place -- swapping the view's page() accessor
    # segfaults Qt. Only the script call is stubbed, and it answers in the
    # same turn, which is what makes the press testable without an event loop.
    win._view.page().runJavaScript = lambda _src, cb: cb(answer)
    win._bar.save.click()


def test_the_storm_globe_save_captures_the_page_and_says_where(scratch, press):
    """The one surface whose Save shipped broken -- an AttributeError on every
    click. Save here is a SCREENSHOT of the globe on screen (the page has no
    engine to re-run), so pressed it hands the launcher the pixels, files them
    beside the page under globe/, and says on its own status line that the
    picture went to the Preview tab."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    kept = os.path.join("kept", "globe", "20260910", "storm_globe.png")
    owner = _Capturer(dst=kept)
    win, _page = _storm_globe(scratch, owner)
    try:
        _shoot(win, title="Tropical Systems", sub="0900Z")
        assert len(owner.shots) == 1, "Save never reached the launcher's keep"
        pixmap, label, where, product = owner.shots[0]
        assert pixmap is not None and not pixmap.isNull(), "no pixels"
        assert label == "Tropical Systems"
        assert where == "0900Z", "the advisory time is what dates the picture"
        assert product == "globe", \
            "the capture belongs beside the page it is a picture of"
        # ONE slide on the deck. The keeper docks the capture itself, so the
        # window must not dock it a second time: it used to, and every press
        # of Save left a pair of identical screenshots on the Preview tab.
        assert len(owner.routed) == 1, \
            f"the screenshot reached the deck {len(owner.routed)} times"
        assert owner.routed[0][0] == [kept]
        assert any("Preview tab" in t for t in _said(win)), _said(win)
        # A screenshot can be taken again -- the button is not a one-shot.
        assert win._bar.save.isEnabled()
    finally:
        _gone(win)


def test_a_storm_globe_capture_that_fails_says_so(scratch, press):
    """A keep that refuses is a sentence on the status line, not a silent
    click: the reader has to know no picture was filed."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    owner = _Capturer(dst=None)            # the keep files nothing
    win, _page = _storm_globe(scratch, owner)
    try:
        _shoot(win)
        assert len(owner.shots) == 1
        assert not owner.routed, "nothing was filed, so nothing to route"
        assert any("could not save" in t for t in _said(win)), _said(win)
        assert win._bar.save.isEnabled()
    finally:
        _gone(win)


def test_the_satrad_save_writes_a_picture_of_the_globe(scratch, press,
                                                       monkeypatch):
    """Save's Screenshot choice is a PICTURE, like every other Save on the
    bar started out (Evan, 2026-09-22: "wait the save button saves to an
    interactive thing? thats awfully redundant. yeah png of course").
    Screenshot flies the shared viewer, so picking it takes FB_PRINT's
    frame and hands it to the launcher's composer, which dresses it as a
    Minimal chart -- credit and all. It used to bake a standalone page
    instead (_bake_standalone, still tested below, no longer on the bar),
    and before that it raised AttributeError on a status line this panel
    does not have: its label is `status`, where the storm globe's is
    `_status`.

    Save opens a menu now (Screenshot / Full-res product / Full-res
    animation -- see _fill_save_menu), so this drives the Screenshot
    QAction directly rather than clicking the button: the same way
    test_satrad_rail.py already reads the flat picker's own save menu,
    and the one that sidesteps a live popup blocking an offscreen test."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    panel = G.SatRadGlobePanel()
    try:
        chrome = panel._page_path()
        os.makedirs(os.path.dirname(chrome), exist_ok=True)
        with open(chrome, "w", encoding="utf-8") as fh:
            fh.write("<html><body>chrome</body>\n"
                     "<script>/* the viewer */</script>\n")
        kept = os.path.join("kept", "globe", "20260910", "satrad_globe.png")
        owner = _Printer(dst=kept)
        panel._owner = owner
        panel._blob = '{"sat": {"label": "the sky at 1200"}}'
        panel._sync_keep()
        import json as _json
        bundle = _json.dumps({"png": _PNG_1PX,
                              "title": "Satellite & Radar — Southeast",
                              "sub": "GOES-East · 1200Z",
                              "valid": "22 Sep 2026 1200Z"})
        panel._view.page().runJavaScript = lambda _src, cb: cb(bundle)
        panel._fill_save_menu()
        shots = [a for a in panel._save_menu.actions()
                if "screenshot" in a.text().lower()]
        assert len(shots) == 1, "no Screenshot choice on the Save menu"
        shots[0].trigger()
        assert len(owner.prints) == 1, "Save never reached the composer"
        got, label, where = owner.prints[0]
        assert got["png"].startswith("data:image/png"), "no pixels"
        assert label == "Satellite & Radar — Southeast"
        assert "1200Z" in where, "the picture is not dated"
        assert any("Preview tab" in t for t in _said(panel)), _said(panel)
        assert panel._bar.save.isEnabled(), "a picture can be taken again"
    finally:
        panel.teardown()
        _gone(panel)


def test_an_html_window_save_hands_its_document_to_the_hook(tmp_path, press):
    """The stitched-globe window keeps through the hook it was built with
    (the launcher passes its _keep_preview) and has no status line, so the
    button reading ✓ Saved for THIS document is the whole answer."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    doc = tmp_path / "global_300mb.html"
    doc.write_text("<html>field</html>", encoding="utf-8")
    asked = []

    def _keep(path):
        asked.append(path)
        return str(tmp_path / "kept" / "global_300mb.html")

    win = G.HtmlWindow("FrostByte — Globe", str(doc), on_keep=_keep)
    try:
        press(win._bar.save)
        assert asked == [str(doc)]
        assert win._bar.save.text() == G.ProductBar.SAVED
        assert not win._bar.save.isEnabled()
    finally:
        _gone(win)


def test_an_html_window_save_that_fails_says_so_and_stays_live(tmp_path,
                                                               press,
                                                               monkeypatch):
    """The hook raises OSError for a copy that will not land. The window
    puts that in front of the reader and leaves the button offering the
    save, rather than greying it as if the copy had worked."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this environment")
    import types
    warned = []
    # A real QMessageBox is modal and would wait forever for a click.
    monkeypatch.setattr(G, "QMessageBox", types.SimpleNamespace(
        warning=lambda *a: warned.append(a)))
    doc = tmp_path / "global_300mb.html"
    doc.write_text("<html>field</html>", encoding="utf-8")

    def _keep(path):
        raise OSError("the output folder is read-only")

    win = G.HtmlWindow("FrostByte — Globe", str(doc), on_keep=_keep)
    try:
        press(win._bar.save)
        assert warned, "the failure was not shown"
        assert any("read-only" in str(part) for part in warned[-1])
        assert win._bar.save.text() == G.ProductBar.SAVE
        assert win._bar.save.isEnabled()
    finally:
        _gone(win)


# ---------------------------------------------------------------------------
# One web view
# ---------------------------------------------------------------------------
def test_a_product_surface_gets_the_view_it_needs():
    """Four surfaces were each making their own, and the four had drifted
    into three: the same profile in all of them, the white-flash cure in
    three, the context-menu suppression in two of those. Each difference is
    invisible until you meet it, and none is a decision anyone would defend
    twice."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("QtWebEngine is not installed here; the launcher builds no web view")
    view, page = G.make_web_view()
    assert page is not None, "no page was made, so nothing holds it"
    # Qt paints a web view WHITE until the document has a background of its
    # own, which on a dark theme is a flash on every load.
    assert view.page().backgroundColor().name().lower() == \
        G.C("terminal_bg").lower()
    from PyQt6.QtCore import Qt as _Qt
    assert view.contextMenuPolicy() == _Qt.ContextMenuPolicy.NoContextMenu


def test_a_document_with_its_own_styling_keeps_its_own_ground():
    """The Weather School is a light page. Painting the theme's dark ground
    behind it IS the flash rather than the cure, and nobody wrote a
    right-click handler for it either."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("QtWebEngine is not installed here; the launcher builds no web view")
    view, _page = G.make_web_view(background=False, menu=True)
    from PyQt6.QtCore import Qt as _Qt
    assert view.contextMenuPolicy() != _Qt.ContextMenuPolicy.NoContextMenu
    assert view.page().backgroundColor().name().lower() != \
        G.C("terminal_bg").lower()


def test_the_page_comes_back_because_someone_has_to_hold_it():
    """A QWebEnginePage whose only owner is the C++ side is collected out
    from under the view and the window goes blank. Returning it is how the
    caller is made to keep it."""
    import inspect
    src = inspect.getsource(G.make_web_view)
    assert "return view, page" in src
    for cls in (G.HtmlWindow, G.StormGlobeWindow, G.SpaceViewPanel,
                G.SatRadGlobePanel):
        assert "self._view, self._page = make_web_view(" in \
            inspect.getsource(cls), cls.__name__


# ---------------------------------------------------------------------------
# A renderer the kernel kills
# ---------------------------------------------------------------------------
def _renderer_dies(page):
    from PyQt6.QtWebEngineCore import QWebEnginePage
    page.renderProcessTerminated.emit(
        QWebEnginePage.RenderProcessTerminationStatus.KilledTerminationStatus,
        9)


def _page_with_hook(view_widget=None):
    if G._FBWebPage is None:
        pytest.skip("no QtWebEngine in this environment")
    view, page = G.make_web_view()
    reloads = []
    page.fb_reload = lambda: reloads.append(1)
    # the view the page answers to: None is "no view to wait on"
    page._fb_view = lambda: view_widget
    # the view comes back too: it owns the page, and dropping it deletes both
    return view, page, reloads


def test_a_killed_renderer_is_reloaded_on_the_model_pages_clock():
    """Only the model page heard renderProcessTerminated. Renderers carry
    oom_score_adj 300 and die first under memory pressure, which left the
    landing globe, the Satellite & Radar globe, the storm globe and the sky
    blank -- every push after it going nowhere -- until the rota happened to
    rebuild that exact product. Now every product page reloads itself, on
    the model page's backoff, and stops trying after the fourth death inside
    the window."""
    import fb_codmodels
    _view, page, reloads = _page_with_hook()
    for n, delay in enumerate((2, 10, 60), start=1):
        _renderer_dies(page)
        timer = getattr(page, "_fb_reload_timer", None)
        assert timer is not None and timer.isActive(), "nothing reloads it"
        assert timer.interval() == delay * 1000
        assert len(reloads) == n - 1, "reloaded in the turn it died"
        timer.stop()
        page._fb_reload_now()                     # the clock runs out
        assert len(reloads) == n
    _renderer_dies(page)                          # a fourth, inside 5 min
    assert not page._fb_reload_timer.isActive()
    page._fb_reload_now()
    assert len(reloads) == 3, "kept reloading a renderer that keeps dying"
    # the model page's own clock, one number in two places
    assert tuple(G._FBWebPage.RELOAD_BACKOFF_S) == \
        tuple(fb_codmodels.ModelBrowser.RELOAD_BACKOFF_S)
    assert G._FBWebPage.RELOAD_WINDOW_S == \
        fb_codmodels.ModelBrowser.RELOAD_WINDOW_S


def test_a_hidden_page_waits_to_be_seen_and_showing_it_starts_afresh():
    """A renderer respawned for a tab nobody is looking at, under memory
    pressure, is the next one killed: it waits for its view to be shown.
    A page that gave up tries again, with a fresh count, when shown."""
    stub = QWidget()
    _view, page, reloads = _page_with_hook(stub)
    _renderer_dies(page)
    page._fb_reload_timer.stop()
    page._fb_reload_now()
    assert reloads == [], "a hidden page was brought back"
    stub.show()
    QApplication.processEvents()
    assert reloads == [1]

    stub2 = QWidget()
    stub2.show()
    _view2, page2, reloads2 = _page_with_hook(stub2)
    for _ in range(4):
        _renderer_dies(page2)
    page2._fb_reload_timer.stop()
    assert page2._fb_gave_up and reloads2 == []
    stub2.hide()
    stub2.show()
    QApplication.processEvents()
    assert reloads2 == [1] and not page2._fb_gave_up
    assert page2._fb_deaths == []


def test_a_page_with_no_hook_reloads_its_url_and_an_owner_can_opt_out():
    if not G.HAVE_WEBENGINE:
        pytest.skip("QtWebEngine is not installed here; the launcher builds no web view")
    from PyQt6.QtCore import QUrl
    from PyQt6.QtWebEngineCore import QWebEnginePage
    _view, page, _reloads = _page_with_hook()
    page.fb_reload = None
    acts = []
    page.triggerAction = lambda action, checked=False: acts.append(action)
    page.url = lambda: QUrl.fromLocalFile("/tmp/meso_globe.html")
    _renderer_dies(page)
    page._fb_reload_timer.stop()
    page._fb_reload_now()
    assert acts == [QWebEnginePage.WebAction.Reload]

    _view2, mine, reloads = _page_with_hook()
    mine.fb_reload_on_crash = False               # the model page's own
    _renderer_dies(mine)
    assert mine._fb_reload_timer is None and reloads == []
    import inspect
    import fb_codmodels
    assert "fb_reload_on_crash = False" in inspect.getsource(
        fb_codmodels.ModelBrowser._ensure_web)


def test_a_swapping_globe_reloads_the_product_it_holds_now(tmp_path):
    """The meso pane and the storm globe swap each new product's payload
    into the live page, so the view's URL is still the FIRST file it
    navigated to. A plain reload would put hours-old weather back on screen
    as if it were current; they reload what they hold now."""
    import inspect
    import types
    import fb_mapwin
    now = tmp_path / "global_500mb_now.html"
    now.write_text("<html></html>")
    urls = []
    web = types.SimpleNamespace(setUrl=lambda u: urls.append(u.toLocalFile()))

    storm = types.SimpleNamespace(_path=str(now), _view=web, _ready=True,
                                  _up=True, _navigated=False)
    G.StormGlobeWindow._reload_after_crash(storm)
    assert urls == [str(now)] and not storm._ready and not storm._up
    assert "self._page.fb_reload = self._reload_after_crash" in \
        inspect.getsource(G.StormGlobeWindow.__init__)

    meso = types.SimpleNamespace(_globe_path=str(now), _globe_web=web,
                                 _globe_web_ready=True, _globe_up=True)
    fb_mapwin.MesoPanel._globe_reload_after_crash(meso)
    assert urls[-1] == str(now) and not meso._globe_web_ready
    assert "page.fb_reload = self._globe_reload_after_crash" in \
        inspect.getsource(fb_mapwin.MesoPanel)


# ---------------------------------------------------------------------------
# A panel whose page can change underneath it
# ---------------------------------------------------------------------------
def test_the_way_home_can_move_while_it_is_out():
    """The Satellite & Radar globe is ONE widget serving two pages, rehomed
    between them as the reader switches. Bringing it back to do that would
    take a full-screen globe off their second monitor because they clicked a
    tab; leaving it alone strands the placeholder on the page they left, so
    the page they are on shows nothing and the one behind it shows a note
    about a window."""
    _host, lay, panel = _slot()
    other = QWidget()
    other_lay = QVBoxLayout(other)
    other_lay.addWidget(QLabel("the other page"))

    panel.pop_out()
    assert lay.count() == 3, "the placeholder is in the page it left"
    assert panel.move_home(other_lay) is True
    assert lay.count() == 2, "the placeholder stayed behind"
    assert other_lay.count() == 2, "the placeholder did not follow"
    panel.put_back()
    assert other_lay.indexOf(panel) >= 0, "it came back to the old page"
    assert lay.indexOf(panel) < 0


def test_moving_the_way_home_is_only_for_a_panel_that_is_out():
    """Docked, the rehome moves the widget itself and this has nothing to
    say -- answering True would make the caller think it had."""
    _host, _lay, panel = _slot()
    other = QVBoxLayout(QWidget())
    assert panel.move_home(other) is False
    assert panel.move_home(None) is False


def test_the_satrad_globe_follows_the_page_rather_than_being_yanked_back():
    """The rehome asks the panel first. Without that it re-parents a
    popped-out globe into a tab, which is a full-screen window vanishing
    because somebody clicked one."""
    import inspect
    src = inspect.getsource(
        G.WeatherLauncherApp._rehome_satrad_globe)
    assert "popped_out" in src and "move_home" in src


# ---------------------------------------------------------------------------
# The save that had to write a page rather than copy one
# ---------------------------------------------------------------------------
def test_the_satrad_save_writes_the_sky_into_the_page(tmp_path, monkeypatch):
    """THIS ONE CANNOT BE A FILE COPY, which is why it had no Save at all.
    fb_sat_globe bakes CHROME -- a bare relief earth and a rack -- and the
    imagery, the radar sheets and the hazard geometry are pushed in from Qt
    through window.FB_OVERLAY on a timer. Copy the file and you have saved
    an empty globe.

    So the save writes a new page: the chrome, with the bundle AND the
    rack's current switches appended behind a load listener. The switches
    matter as much as the bundle -- without them the saved page opens with
    the overlay loaded and every layer off, which is a rack naming imagery
    over a bare globe."""
    panel = G.SatRadGlobePanel.__new__(G.SatRadGlobePanel)
    page = tmp_path / "satrad_globe.html"
    page.write_text("<html><body>chrome</body>\n</html>\n"
                    "<script>/* the viewer */</script>\n", encoding="utf-8")
    panel._blob = '{"sat":{"label":"a </script> label"}}'
    panel._page_path = lambda: str(page)
    panel._layer_js = lambda: [
        "window.FB_LAYER && window.FB_LAYER('sat', true, true);",
        "window.FB_LAYER && window.FB_LAYER('radar', false, true);"]
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(tmp_path / "scratch"))

    out = G.SatRadGlobePanel._bake_standalone(panel)
    assert out and os.path.exists(out)
    baked = open(out, encoding="utf-8").read()
    assert "/* the viewer */" in baked, "the chrome did not survive"
    assert "window.FB_OVERLAY(" in baked
    assert "FB_LAYER('sat', true, true)" in baked
    assert "FB_LAYER('radar', false, true)" in baked
    # the sweep takes it from globe/<date>/, beside the storm globe
    assert os.path.basename(os.path.dirname(out)).isdigit()
    # and a "</script>" inside the bundle must not close the block early --
    # json leaves the forward slash alone, so it is escaped on the way in
    assert "a <\\/script> label" in baked
    assert baked.count("</script>") == baked.count("<script>")


def test_nothing_to_save_before_the_sky_arrives():
    """The button is live once there is a page AND a bundle. Pressed before
    either, it must say so rather than write half a globe."""
    panel = G.SatRadGlobePanel.__new__(G.SatRadGlobePanel)
    panel._blob = ""
    panel._page_path = lambda: "/nonexistent/satrad_globe.html"
    assert G.SatRadGlobePanel._bake_standalone(panel) is None


def test_the_rack_is_said_once_and_used_twice():
    """The live push and the saved copy have to agree about which layers are
    on, so they read the same list. Two of them is how a saved page ends up
    showing something the pane never did."""
    import inspect
    src = inspect.getsource(G.SatRadGlobePanel)
    assert "def _layer_js(" in src
    # the push says it to the page, the bake says it to the file
    assert "for js in self._layer_js():" in src


def test_a_new_sky_is_a_new_product():
    """A save stops describing what is on screen the moment the next fetch
    lands, so the button has to come back."""
    import inspect
    src = inspect.getsource(G.SatRadGlobePanel._push_bundle)
    assert "self._kept = False" in src and "_sync_keep()" in src


# ---------------------------------------------------------------------------
# Browsing a range before keeping any of it
#
# Evan, 2026-09-15: "I'd like to be able to browse the model images before
# downloading them like college of dupage does with their sliding bar." The
# slider was already there; what it lacked was a TIME on it and any way to take
# one frame out. Both halves are pinned here, and so is the rule that keeps the
# first half honest — a label the run cannot stand behind is not shown at all.
# ---------------------------------------------------------------------------
def test_the_scrub_is_labelled_by_hour_off_the_command_that_ran():
    """"frame 7 of 13" is not a thing anyone is looking for; F036 is. The
    engines number frames and say nothing about time, so the range is read back
    off the argv rather than taught to twenty of them one at a time."""
    assert G.anim_frame_labels(["x", "--fhr", "0-72/6", "--animate"], 13) == (
        "F000", "F006", "F012", "F018", "F024", "F030", "F036", "F042",
        "F048", "F054", "F060", "F066", "F072")
    # The archive scroll runs the other way, toward now.
    past = G.anim_frame_labels(["x", "--past", "24-0/3"], 9)
    assert past[0] == "\u221224 h" and past[-1] == "now"
    # A default step is one hour, not "no step".
    assert len(G.anim_frame_labels(["x", "--fhr", "1-18"], 18)) == 18


def test_a_short_run_is_left_unlabelled_rather_than_mislabelled():
    """THE RULE THAT MAKES THE LABELS SAFE. A run can write fewer frames than
    its range asked for — a tier that would not fetch, a lead past the model's
    horizon — and nothing says WHICH hour went missing. Labelling anyway would
    put the wrong hour on every frame after the gap: a chart wearing a time it
    is not, which is worse than no time at all."""
    assert G.anim_frame_labels(["x", "--fhr", "0-72/6"], 11) == ()
    assert G.anim_frame_labels(["x", "--fhr", "24"], 5) == ()        # not a range
    assert G.anim_frame_labels(["x", "--sector", "global"], 5) == ()  # no range
    assert G.anim_frame_labels([], 0) == ()


def test_the_player_shows_the_hour_and_falls_back_to_the_count():
    from PyQt6.QtGui import QImage
    import tempfile
    d = tempfile.mkdtemp()
    for i in range(3):
        img = QImage(8, 8, QImage.Format.Format_RGB32)
        img.fill(0x202020)
        assert img.save(os.path.join(d, f"frame_{i:03d}.png"))

    class _Owner:
        pass
    w = G.AnimPlayer(_Owner())
    assert w.load(d, fps=5, autoplay=False,
                  labels=("F000", "F006", "F012")) is not False
    assert w.frame_label(1) == "F006"
    assert w.frame_count_label.text() == "F000"
    # Frame 2 of 3 is still in the tooltip — the index did not go away, it
    # stopped being the headline.
    w.scrub.setValue(1)
    assert w.frame_count_label.text() == "F006"
    assert "2 of 3" in w.frame_count_label.toolTip()

    # No labels (or a label list that does not match what decoded): the
    # counter it always showed.
    w.load(d, fps=5, autoplay=False)
    assert w.frame_count_label.text() == "1/3"
    w.load(d, fps=5, autoplay=False, labels=("F000", "F006"))
    assert w.frame_count_label.text() == "1/3", \
        "labels shorter than the decoded frames were used anyway"


def _wait_loaded(w, seconds=20):
    import time as _t
    end = _t.time() + seconds
    while getattr(w, "_loading", False) and _t.time() < end:
        app.processEvents()
        _t.sleep(0.005)
    app.processEvents()


def test_a_long_loop_shows_frame_zero_now_and_decodes_the_rest_off_the_gui_thread(
        tmp_path):
    """A fan is 65 to 200 frames of 2600-pixel PNG. load() decoded and
    smooth-scaled every one of them on the GUI thread, every time the slide
    was paged to: an 8 to 36 second freeze of the whole app. Frame 0 is on
    screen when load() returns; the rest arrive as they decode."""
    from PyQt6.QtGui import QImage
    n = 24
    for i in range(n):
        img = QImage(64, 48, QImage.Format.Format_RGB32)
        img.fill(0x101010 * (i % 12 + 1))
        assert img.save(str(tmp_path / f"frame_{i:03d}.png"))
    (tmp_path / "frame_007.png").write_bytes(b"not a png")   # one bad frame
    labels = tuple(f"F{3 * i:03d}" for i in range(n))

    class _Owner:
        pass
    w = G.AnimPlayer(_Owner())
    assert w.load(str(tmp_path), fps=10, autoplay=True, labels=labels)
    decoded = sum(1 for f in w._frames if f is not None)
    assert decoded == 1, \
        f"load() decoded {decoded} of {n} frames before returning"
    assert w.frame_count_label.text() == "F000"
    assert w.label.pixmap() is not None and not w.label.pixmap().isNull()

    # scrubbing ahead of the decode says so, under the right label
    w.scrub.setValue(20)
    assert w.frame_count_label.text() == "F060"

    _wait_loaded(w)
    assert not w._loading
    assert len(w._frames) == n - 1 and all(f is not None for f in w._frames), \
        "the unreadable frame was not dropped, or a frame never arrived"
    # labels followed their frames past the dropped one
    assert w._labels[6] == "F018" and w._labels[7] == "F024"
    assert w.frame_count_label.text() == w._labels[w._idx]
    # and it plays
    w.play()
    before = w._idx
    w._advance()
    assert w._idx == (before + 1) % len(w._frames)
    w.reset()


def test_the_player_reads_the_model_pages_proxy_when_it_is_current(tmp_path):
    """The model page already writes a 1600-pixel JPEG beside each fan frame;
    decoding that instead of the full PNG is most of the cost gone."""
    from PyQt6.QtCore import QSize
    from PyQt6.QtGui import QImage
    import fb_model_web
    png = tmp_path / "frame_000.png"
    img = QImage(80, 60, QImage.Format.Format_RGB32)
    img.fill(0xFF0000)
    assert img.save(str(png))
    got = G.AnimPlayer._decode(str(png), QSize(40, 30))
    assert got is not None and got.pixelColor(20, 15).red() > 200
    proxy = QImage(80, 60, QImage.Format.Format_RGB32)
    proxy.fill(0x0000FF)
    assert proxy.save(fb_model_web.proxy_path(str(png)), "JPG")
    assert fb_model_web.has_proxy(str(png))
    got = G.AnimPlayer._decode(str(png), QSize(40, 30))
    assert got.pixelColor(20, 15).blue() > 200, "the proxy was not read"
    assert G.AnimPlayer._decode(str(tmp_path / "gone.png"), QSize(40, 30)) is None


def test_save_this_frame_keeps_one_hour_where_it_can_be_found(tmp_path,
                                                             monkeypatch):
    """The downloading half. 💾 Save on the bar above keeps the whole frames
    FOLDER, which is right for a loop and useless for "I slid to F036 and I
    want that one" — and a single chart filed inside a folder named for an
    animation is a chart nobody finds again. It lands beside the folder, in
    the output scheme's own product/date directory, carrying the run it came
    from and the hour it is."""
    import fb_paths
    prev = tmp_path / "preview"
    out = tmp_path / "output"
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(out))
    anim = prev / "forecast_maps" / "20260915" / "anim_fcst_gfs_vort500_2026"
    anim.mkdir(parents=True)
    for i in range(3):
        (anim / f"frame_{i:03d}.png").write_bytes(b"\x89PNG")

    class _Stub:
        _is_preview_path = staticmethod(G.WeatherLauncherApp._is_preview_path)
    keep = G.WeatherLauncherApp._keep_anim_frame

    dest = keep(_Stub(), str(anim / "frame_001.png"), "F036")
    assert os.path.relpath(dest, out) == os.path.join(
        "forecast_maps", "20260915", "anim_fcst_gfs_vort500_2026_F036.png")
    assert os.path.exists(dest)
    # A display label is not a filename: the archive scroll's minus sign and
    # its space have to come out the other side as something a filesystem and
    # a person can both read.
    dest = keep(_Stub(), str(anim / "frame_002.png"), "\u221212 h")
    assert os.path.basename(dest).endswith("_m12h.png")
    # An unlabelled frame still gets a name rather than a collision.
    dest = keep(_Stub(), str(anim / "frame_000.png"), "")
    assert os.path.basename(dest).endswith("_frame_000.png")

    # A loop already kept: the frame goes beside its folder, not back out of
    # the tree it is already in.
    kept = out / "forecast_maps" / "20260915" / "anim_kept"
    kept.mkdir(parents=True)
    (kept / "frame_004.png").write_bytes(b"\x89PNG")
    dest = keep(_Stub(), str(kept / "frame_004.png"), "F048")
    assert os.path.dirname(dest) == str(kept.parent)


def test_save_this_frame_on_an_unlabeled_loop_is_named_for_the_frame():
    """A loop whose labels were declined shows "2/3" on the bar. That is bar
    text: handed to the keeper it was stripped to "…_23.png", which reads as
    nothing. No label goes over, so the keeper uses the frame's own name."""
    from PyQt6.QtGui import QImage
    import tempfile
    d = tempfile.mkdtemp()
    for i in range(3):
        img = QImage(8, 8, QImage.Format.Format_RGB32)
        img.fill(0x202020)
        assert img.save(os.path.join(d, f"frame_{i:03d}.png"))
    asked = []

    class _Owner:
        def _keep_anim_frame(self, path, label=""):
            asked.append((os.path.basename(path), label))
            return os.path.join(d, "kept.png")

        def _flash_status(self, *_a, **_k):
            pass

    w = G.AnimPlayer(_Owner())
    assert w.load(d, fps=5, autoplay=False) is not False
    w.scrub.setValue(1)
    assert w.frame_label(1) == "2/3"              # the bar still counts
    w.keep_frame()
    assert asked == [("frame_001.png", "")], asked

    # A labeled loop still sends the hour.
    asked.clear()
    w.load(d, fps=5, autoplay=False, labels=("F000", "F006", "F012"))
    w.scrub.setValue(2)
    w.keep_frame()
    assert asked == [("frame_002.png", "F012")], asked


def test_the_browse_door_says_what_it_is_for():
    """The control was named after its by-product. The MP4 is one of the
    things a range run makes; the other is the stack you slide through, which
    is the one this was asked for."""
    import inspect
    src = inspect.getsource(G.WeatherLauncherApp.setup_regional_maps_tab)
    assert 'QRadioButton("Browse hours (+ MP4)")' in src
    assert '"Animation (MP4)"' not in src


# ---------------------------------------------------------------------------
# The recipe key
#
# A fan is only reusable if "is this the same chart" has an honest answer. The
# command IS the recipe; the key is that command with the two flags that change
# how you WATCH it taken out.
# ---------------------------------------------------------------------------
def test_the_recipe_key_names_the_product_not_the_window():
    """The key identifies the CHART, not which hours of it you asked for or
    how fast you watch them. Dropping the window is what lets one long fan be
    built in pieces and still file under one name — see fan_key."""
    base = ["/py", "/x/forecast_maps.py", "vort500", "--model", "hrrr"]
    k = G.fan_key(base + ["--fhr", "0-24/3", "--animate", "--fps", "8"])
    # A look change's epoch rides the key too (fb_ana_rota.CHART_EPOCH): that
    # is a change to the picture, so it is the key's business.
    import fb_ana_rota
    tail = fb_ana_rota.epoch(base)
    assert k == " ".join(["forecast_maps.py", "vort500", "--model", "hrrr"]
                         + list(tail))
    assert tail, "vort500 lost its epoch -- or the rota stopped keying looks"
    # Same product, a different slice of it, a different frame rate: one key.
    assert k == G.fan_key(base + ["--fhr", "24-48/3", "--animate",
                                  "--fps", "30"])
    # ...and everything that changes the PICTURE changes the key.
    for differ in (["--model", "gfs"], ["--sector", "mw"], ["--roads"],
                   ["--model", "hrrr", "--run", "2026091512"]):
        other = ["/py", "/x/forecast_maps.py", "vort500"] + differ
        assert G.fan_key(other + ["--animate"]) != k, differ
    assert G.fan_key([]) == "" and G.fan_key(["/py"]) == ""


def test_the_key_is_read_off_the_command_and_not_kept_beside_it():
    """The failure this shape exists to prevent has no symptom: a hand-kept
    tuple that forgets a flag serves a fan of a DIFFERENT chart under the right
    label, and you still get a picture. So the key is derived, and the deriving
    is one function both the rota and Generate call."""
    import inspect
    src = inspect.getsource(G.WeatherLauncherApp._fcst_anim_spec)
    assert "fan_key(" in src, "the spec stopped deriving its own key"


# ---------------------------------------------------------------------------
# ⧉ Products / Ctrl+P brings a loop back as a loop
# ---------------------------------------------------------------------------
class _DeckRecorder:
    """The product window, as far as the launcher's doors in reach it."""
    def __init__(self):
        self.slides = []

    def add_slides(self, slides, run_title="", product=None):
        self.slides.extend(slides)

    def set_stack(self, title, paths):
        self.add_slides([G._Slide(path=p) for p in paths], title)

    def add_anim(self, frames_dir, count, fps, mp4, note, title="", labels=(),
                 paths=()):
        self.add_slides([G._Slide(title=title, path=frames_dir, anim={
            "dir": frames_dir, "count": count, "fps": fps, "mp4": mp4,
            "note": note, "labels": tuple(labels), "paths": tuple(paths)})])

    def surface(self):
        pass


class _Launcher:
    W = G.WeatherLauncherApp
    _on_anim_result = W._on_anim_result
    _open_product_popup = W._open_product_popup
    _reopen_last_products = W._reopen_last_products

    def __init__(self):
        self.deck = _DeckRecorder()
        self._last_product_batch = None
        self.tagged = []
        self.synced = 0

    def _product_window(self):
        return self.deck

    def _update_deck_nav(self):
        pass

    def _sync_products_btn(self, *a, **k):
        # The launcher keeps the ⧉ Products button in step with the deck; the
        # stub has no button, only the method the deck road calls.
        self.synced += 1

    def _remember_tagged(self, tag, count):
        # The real launcher files the slides a tagged run just added, so a
        # row's Find and Save can come back to them. Nothing here reads them
        # back; the stub only has to exist, the way the launcher's does.
        self.tagged.append((tag, count))

    def _fan_register(self, *a, **k):
        return None


def test_reopening_the_last_products_brings_a_loop_back_as_a_loop(tmp_path):
    """Browse hours lands (or a pre-built fan is served), Clear, then ⧉
    Products / Ctrl+P: the deck got ONE still slide whose path was the frames
    folder, and the pager showed "Preview failed" instead of the loop. A fan
    built in pieces lists its frames across several folders, so only the
    loop's own descriptor can bring all of it back, hour labels included."""
    first, second = tmp_path / "anim_a", tmp_path / "anim_b"
    frames = []
    for d, n in ((first, 2), (second, 1)):
        d.mkdir()
        for i in range(n):
            f = d / f"frame_{i:03d}.png"
            f.write_bytes(b"\x89PNG")
            frames.append(str(f))
    labels = ("F000", "F006", "F012")
    app_ = _Launcher()
    app_._on_anim_result(str(first), 3, 8, "", "pre-built", "fan", None,
                         labels, "", (), tuple(frames))
    app_.deck.slides.clear()                        # Clear
    app_._reopen_last_products()
    assert len(app_.deck.slides) == 1
    s = app_.deck.slides[0]
    assert s.is_anim, "the loop came back as a still slide of a folder"
    assert s.anim["paths"] == tuple(frames) and s.anim["labels"] == labels
    assert s.anim["fps"] == 8 and s.anim["note"] == "pre-built"

    # The window's own record of a deck (what 💾 Save leaves for the reopen)
    # keeps the loop too, beside a still.
    still = tmp_path / "chart.png"
    still.write_bytes(b"\x89PNG")

    class _Deck:
        _slides = [G._Slide(path=str(still)), s]
    items = G.ProductWindow.batch(_Deck())
    app_._last_product_batch = ("deck", items)
    app_.deck.slides.clear()
    app_._reopen_last_products()
    kinds = [t.is_anim for t in app_.deck.slides]
    assert kinds == [False, True]
    assert app_.deck.slides[1].anim["paths"] == tuple(frames)


# ---------------------------------------------------------------------------
# A saved web page in the deck
# ---------------------------------------------------------------------------
class _DeckOwner(QWidget):
    """As much launcher as a bare ProductWindow asks of its owner."""
    _last_product_batch = None

    def _is_preview_path(self, p):
        return False

    def _preview_paths(self, ps):
        return []

    def _forget_popup(self, w):
        pass


def test_a_saved_page_is_shown_as_a_page_not_read_as_a_picture(tmp_path):
    """💾 Save on the Live Sky routes its kept .html to the deck like any
    product. The deck had three kinds of slide and a page was none of them,
    so it fell through to the PNG loader: the name in the jump box over
    "Preview failed: …live_sky_KVPC….html" (Evan, 2026-09-18). A page is a
    document -- it gets a browser pane, loaded only while it is the slide
    on screen, and Explain (which reads a picture) stands down."""
    if not G.HAVE_WEBENGINE:
        pytest.skip("no QtWebEngine in this build")
    page = tmp_path / "live_sky_KVPC_0136Z.html"
    page.write_text("<!doctype html><title>sky</title><body>sky</body>")
    s = G._Slide(path=str(page))
    assert s.is_web and not (s.live or s.is_anim or s.is_text)
    assert not G._Slide(path=str(tmp_path / "chart.png")).is_web

    owner = _DeckOwner()
    win = G.ProductWindow(owner, "", [])
    try:
        win.add_slides([s], "Live Sky")
        w = win.stack.currentWidget()
        assert isinstance(w, G.QWebEngineView), type(w).__name__
        assert w.url().toLocalFile() == str(page)
        assert not win.explain_btn.isEnabled()
        assert win.folder_btn.isEnabled()
        # Paging away lets the document go; paging back brings it home.
        win.add_text("hello", "words")
        assert w.url().toString() == "about:blank"
        win._goto(0)
        assert w.url().toLocalFile() == str(page)
    finally:
        win.close()


def _enlarged_over(launcher, far=False):
    """A panel from a slot in `launcher`, enlarged -- over the launcher's
    middle, or (far) off to one side as if on another monitor."""
    lay = QVBoxLayout(launcher)
    panel = _Panel()
    panel._owner = launcher
    lay.addWidget(panel)
    launcher.resize(800, 600)
    launcher.show()
    panel.pop_out()
    g = launcher.frameGeometry()
    panel.setGeometry(g.translated(g.width() * 3, 0) if far else g)
    QApplication.processEvents()
    return panel


def test_a_save_from_an_enlarged_window_steps_aside_for_the_preview_tab():
    """Save docks on the Preview tab and raises it -- inside the launcher,
    which an enlarged window (a child of it, so always above it) covers.
    Evan asked three times: the product landed and nobody could see it."""
    launcher = QWidget()
    panel = _enlarged_over(launcher)
    try:
        panel.uncover_owner()
        QApplication.processEvents()
        assert panel.isMinimized(), "the enlarged window still covers Preview"
        assert panel.popped_out, "stepping aside is not putting it back"
    finally:
        panel.showNormal()
        panel.put_back()


def test_an_enlarged_window_on_another_monitor_is_left_where_it_is():
    launcher = QWidget()
    panel = _enlarged_over(launcher, far=True)
    try:
        panel.uncover_owner()
        QApplication.processEvents()
        assert not panel.isMinimized()
    finally:
        panel.put_back()


def test_the_mesoanalysis_pane_steps_aside_the_same_way():
    """fb_mapwin cannot import the launcher, so it carries its own copy of
    the step; this holds the copy to the same behavior."""
    import fb_mapwin
    launcher = QWidget()
    panel = _enlarged_over(launcher)
    try:
        fb_mapwin.MesoPanel._uncover_owner(panel)
        QApplication.processEvents()
        assert panel.isMinimized()
    finally:
        panel.showNormal()
        panel.put_back()
