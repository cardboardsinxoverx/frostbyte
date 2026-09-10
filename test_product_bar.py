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

  * AnimPlayer's "Save loop" writes a self-contained loop PAGE, which is a
    different artifact from the frame beside it. A shared word there would be
    two things under one name, which is the problem, not the cure.
  * The product window keeps Save this AND Save all, because it has a deck.
    Both are in the family.
  * The Satellite & Radar globe has no Save: its page carries no weather (the
    imagery is pushed in from Qt), so a file copy would save an empty globe.
    It has no Enlarge either, because one panel serves two pages and is
    rehomed between them, which PopsOut's remembered slot cannot survive.
"""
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


def test_every_save_on_a_product_surface_is_in_the_family():
    """"Save loop" is allowed to differ -- it writes a self-contained loop
    PAGE, which is a different artifact from the frame beside it -- but it
    still has to READ as a save, and nothing on these surfaces may not.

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


def test_the_storm_globe_can_now_keep_its_own_page():
    """The one that was missing outright. Its bar had a Screenshot, which
    files a PICTURE of the globe, and nothing that kept the page you can
    still spin -- so the interactive one quietly expired in the scratch."""
    import inspect
    src = inspect.getsource(G.StormGlobeWindow)
    assert "on_save=self._keep_clicked" in src
    assert "keep_to_output(" in src


# ---------------------------------------------------------------------------
# One web view
# ---------------------------------------------------------------------------
def test_a_product_surface_gets_the_view_it_needs():
    """Four surfaces were each making their own, and the four had drifted
    into three: the same profile in all of them, the white-flash cure in
    three, the context-menu suppression in two of those. Each difference is
    invisible until you meet it, and none is a decision anyone would defend
    twice."""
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
