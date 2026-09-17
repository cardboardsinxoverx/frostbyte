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
    assert k == "forecast_maps.py vort500 --model hrrr"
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

    def _product_window(self):
        return self.deck

    def _update_deck_nav(self):
        pass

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
