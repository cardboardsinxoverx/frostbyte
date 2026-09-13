"""The Space & Astro tab's map IS the sky, over the reader's own spot.

Evan: "one of them should default as the view in the GUI, not just a window
for it... make this the default view in the GUI for the users location."

That is the shape Tropical already has — its map is the storm globe — and
this is the second tab to take it. What the default costs is the picker it
replaces, which answered two things the sky does not (which aurora
hemisphere, and click-to-fill the location box), so the swap back is tested
here too.

WHAT THESE PIN.

1. THE SKY OWNS THE MAP SLOT, and the shared picker is parked rather than
   stacked under it. Two world maps in one column is what _rehome_specialty
   _map's Tropical branch exists to prevent, and this walks the same path.

2. THE SWAP GOES BOTH WAYS. The picker is shared by eight sub-tabs, so it
   cannot carry a button that means something on only one of them — the
   🗺 Picker / 🔭 Sky control lives beside "Hide map" and has to survive
   being pressed twice.

3. IT FOLLOWS THE LOCATION BOX. The sky is over wherever the Astro row is
   pointed, without a second control to keep in step.

4. ARRIVING AT THE TAB IS CHEAP. aim() runs on every rehome, and a rebuild
   costs a subprocess and a 10 MB page — so the same spot inside the
   freshness window must not start one.

5. NOTHING BUILDS A WEB VIEW DURING CONSTRUCTION. _apply_specialty_mode
   fires while the sub-tabs are still being added; building a QWebEngineView
   there aborts the process, and would make every GUI test that merely
   stands a launcher up pay for a page it never looks at.
"""
# Import order is load-bearing — see test_globe_in_tab.py's header: QtWebEngine
# has to be imported before a QApplication exists, so the platform is set, the
# app module is imported, and only THEN is the QApplication made.
import os
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest                                                  # noqa: E402

import frostbyte_gui as G                                      # noqa: E402
from PyQt6.QtCore import QProcess                              # noqa: E402
from PyQt6.QtWidgets import QApplication                       # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

pytestmark = pytest.mark.skipif(
    not G.HAVE_WEBENGINE, reason="the embedded sky needs QtWebEngine")

_win = None
TAB = "Space & Astro"
_BUILDS = []


@pytest.fixture(scope="module", autouse=True)
def _stub_builds():
    """Stub the build BEFORE the launcher exists, not after.

    A real build is a subprocess and a 10 MB page, and these tests are about
    WHERE the panel goes and WHEN it decides to rebuild -- not about the
    page. The ordering is the load-bearing part: _enable_tropical_globe
    rehomes the map, and if the restored sub-tab is already Space & Astro
    that is itself enough to start one. Patching in a function-scoped
    fixture that depends on `win` is too late by exactly that much, and
    leaves a QProcess running past the end of the run.
    """
    def _fake(self, kind, loc, where):
        """Stand in for the SUBPROCESS, not for what happens after it.

        The first cut stopped at recording the build, which quietly skipped
        everything _done does when a real one lands -- so the Save button
        was never resynced and the tests were asking about a panel state
        production never reaches. A double that short-circuits the code
        under test is a double that passes when the code is broken.
        """
        _BUILDS.append((kind, loc, where))
        path = "/tmp/not-a-real-page.html"
        self._built[kind] = {
            "path": path, "at": time.time(),
            "for": ((round(where[0], 3), round(where[1], 3))
                    if where else None),
            # AND THE INSTANT, because _done records it and this double
            # exists to be what _done is. The panel keys a built page on the
            # place AND the moment (the Astro row's Date/Time boxes), so a
            # double that only remembers the place makes every dated page
            # look like a different page and rebuild on sight.
            "when": tuple(getattr(self, "_want_when", ("", "")))}
        self._kept.discard(kind)
        self._load(path, kind, where)

    real = G.SpaceViewPanel._build
    G.SpaceViewPanel._build = _fake
    yield
    G.SpaceViewPanel._build = real


@pytest.fixture(scope="module")
def win(_stub_builds):
    global _win
    if _win is None:
        _win = G.WeatherLauncherApp()
        _win._update_config = lambda **kv: None   # never write real settings
        _win._enable_tropical_globe()             # the "window is up" gate
        QApplication.processEvents()
    return _win


@pytest.fixture(autouse=True)
def no_real_builds(win):
    """The builds THIS test asked for, and a tab that starts on the sky."""
    win._space_sky_wanted = True
    del _BUILDS[:]
    yield _BUILDS


def _main_tab(win, name):
    for i in range(win.tabs.count()):
        if win._tab_name(i) == name:
            win.tabs.setCurrentIndex(i)
            QApplication.processEvents()
            return True
    return False


def _slotless_tab(win):
    """Front a main tab that has nowhere to dock a product; return its name.

    NOT a hardcoded name. Two tests below used to say "Preview" -- the
    launcher's deck tab, until the product window took that job and the tab
    went with it -- and both then failed on a tab name while the thing they
    were actually about, the router's fallback, still worked perfectly.
    What they need is any tab with no slot, the app has several, and
    _view_host is the authority on which: ask it rather than remembering.
    """
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        QApplication.processEvents()
        if win._view_host() is None:
            return win._tab_name(i)
    return None


def _goto(win, name=TAB):
    """The MAIN tab as well as the sub-tab.

    _specialty_goto only drives the sub-strip, and the app launches on
    Mesoanalysis — so a test that only moved the sub-tab was asking about
    Space & Astro while the launcher was showing something else, which is
    exactly the state _view_host is right to refuse."""
    _main_tab(win, "Specialty Plots")
    win._specialty_goto(name)
    QApplication.processEvents()
    return win._sub_tab_name(win.specialty_subtabs)


# ---------------------------------------------------------------------------
# Rule 1 -- the sky owns the map slot
# ---------------------------------------------------------------------------
def test_the_tab_opens_on_the_sky(win):
    assert _goto(win) == TAB
    panel = getattr(win, "_sky_panel", None)
    assert panel is not None, "no sky panel was built for Space & Astro"
    host = win._specialty_rail_hosts.get(TAB)
    assert host is not None
    assert panel.parentWidget() is host, "the sky is not in the tab's map slot"


def test_the_shared_picker_is_parked_not_stacked(win):
    _goto(win)
    # the hub strip above the tabs is where the picker goes to be out of the
    # way, and it stays hidden -- see _rehome_specialty_map's globe branch
    assert not win._specialty_card.isVisible()
    picker = win._specialty_panel
    host = win._specialty_rail_hosts.get(TAB)
    assert picker.parentWidget() is not host, "two world maps in one column"


def test_another_tab_still_gets_the_picker(win):
    """The sky is one tab's map, not a global swap — the other seven keep
    the picker they have always had."""
    assert _goto(win, "Climate") == "Climate"
    host = win._specialty_rail_hosts.get("Climate")
    assert win._specialty_panel.parentWidget() is host
    panel = getattr(win, "_sky_panel", None)
    if panel is not None:
        assert panel.parentWidget() is not host


# ---------------------------------------------------------------------------
# Rule 2 -- the swap goes both ways
# ---------------------------------------------------------------------------
def test_the_picker_can_be_asked_for_and_given_back(win):
    _goto(win)
    host = win._specialty_rail_hosts.get(TAB)
    panel = win._sky_panel

    win._space_sky_wanted = False              # what the 🗺 Picker button sets
    win._rehome_specialty_map()
    QApplication.processEvents()
    assert win._specialty_panel.parentWidget() is host, \
        "asking for the picker did not bring it back"
    assert panel.parentWidget() is not host, \
        "the sky stayed on the host and would sit over the picker"

    win._space_sky_wanted = True
    win._rehome_specialty_map()
    QApplication.processEvents()
    assert panel.parentWidget() is host, "the sky did not come back"
    assert win._specialty_panel.parentWidget() is not host


# ---------------------------------------------------------------------------
# Rules 3 and 4 -- it follows the location box, and arriving is cheap
# ---------------------------------------------------------------------------
def test_it_is_built_for_the_location_box(win, no_real_builds):
    _goto(win)
    panel = win._sky_panel
    win.astro_loc.setText("KJFK")
    panel.aim(force=True)
    assert no_real_builds, "no build was asked for"
    kind, loc, where = no_real_builds[-1]
    assert kind == "sky" and loc == "KJFK"
    assert where is not None and abs(where[0] - 40.6) < 1.0, where


def test_arriving_again_does_not_rebuild(win, no_real_builds):
    _goto(win)
    panel = win._sky_panel
    win.astro_loc.setText("KVPC")
    panel.aim(force=True)
    n = len(no_real_builds)
    for _ in range(3):
        panel.aim()                    # what every rehome does
    assert len(no_real_builds) == n, "arriving at the tab rebuilt the page"


def test_a_new_location_does_rebuild(win, no_real_builds):
    _goto(win)
    panel = win._sky_panel
    win.astro_loc.setText("KVPC")
    panel.aim(force=True)
    n = len(no_real_builds)
    win.astro_loc.setText("KSEA")
    panel.aim()
    assert len(no_real_builds) == n + 1, "moving the observer did not rebuild"


def test_a_stale_page_rebuilds(win, no_real_builds):
    _goto(win)
    panel = win._sky_panel
    win.astro_loc.setText("KVPC")
    panel.aim(force=True)
    n = len(no_real_builds)
    # the payload's clock window still COVERS now; what has rotted is where
    # "now" sits on the rail, which is what the age check is about
    spec = G.SpaceViewPanel.PAGES["sky"]
    panel._built["sky"]["at"] = time.time() - spec["max_age"] - 1
    panel.aim()
    assert len(no_real_builds) == n + 1, "a stale page was left on screen"


def test_one_build_at_a_time(win, no_real_builds):
    """A reader tabbing through airport codes must not queue six builds."""
    _goto(win)
    panel = win._sky_panel
    panel._proc = QProcess(panel)      # pretend a build is running
    try:
        n = len(no_real_builds)
        panel.aim("KORD", force=True)
        panel.aim("KDEN", force=True)
        assert len(no_real_builds) == n, "a second build started"
        assert panel._pending == ("sky", "KDEN"), \
            "only the LAST ask should survive"
    finally:
        panel._proc = None


def test_a_build_that_cannot_start_releases_the_guard(win):
    """QProcess emits errorOccurred and NOT finished when a process fails to
    start, so the one-at-a-time guard has to be released from there too --
    otherwise a missing interpreter costs the tab its map for the rest of
    the session, and nothing ever tries again."""
    _goto(win)                      # the panel is made on first arrival
    panel = win._sky_panel
    # a REAL QProcess, never started: the guard's teardown calls deleteLater
    # on whatever is in _proc, and a stand-in that cannot would be testing
    # the stand-in
    panel._proc = QProcess(panel)
    panel._pending = ("sky", "KORD")
    panel._failed_to_start()
    assert panel._proc is None, "the guard latched on"
    assert panel._pending is None
    # ...and the panel can build again
    n = len(_BUILDS)
    panel.aim("KVPC", force=True)
    assert len(_BUILDS) == n + 1


# ---------------------------------------------------------------------------
# The rail's buttons push a VIEW, not a job
# ---------------------------------------------------------------------------
def test_the_buttons_push_a_page_into_the_tab(win, no_real_builds):
    """Evan: "I'd like for these buttons here to push a new view to the main
    GUI, not having to find it in the jobs section." A job card is the right
    home for a product that ends in a FILE; these three end in a page you
    look at, and the tab already has the place to look."""
    for handler, kind in ((win.on_run_space_globe, "globe"),
                          (win.on_run_space_dash, "swx"),
                          (win.on_run_space_sky, "sky")):
        del _BUILDS[:]
        # ...from cold. A page already cached and fresh is CORRECTLY not
        # rebuilt, so leaving the cache in place would have this asserting
        # that the panel is bad at its job.
        p = getattr(win, "_sky_panel", None)
        if p is not None:
            p._built.clear()
        handler()
        QApplication.processEvents()
        assert _BUILDS, f"{kind}: nothing was built"
        assert _BUILDS[-1][0] == kind, _BUILDS[-1]
        assert win._sky_panel._kind == kind


def test_a_page_already_on_screen_is_not_rebuilt(win, no_real_builds):
    """The other half of the same rule: pressing the button for the page you
    are already looking at must not cost a subprocess and 18 MB."""
    win.on_run_space_globe()
    QApplication.processEvents()
    n = len(_BUILDS)
    win.on_run_space_globe()
    QApplication.processEvents()
    assert len(_BUILDS) == n, "re-pressing the button rebuilt the page"


def test_a_button_makes_the_tab_current_and_the_panel_visible(win):
    """It has to work whether or not the reader has been to the tab yet,
    and whether or not they had swapped to the picker."""
    _goto(win, "Climate")
    win._space_sky_wanted = False           # they had asked for the picker
    win.on_run_space_dash()
    QApplication.processEvents()
    assert win._sub_tab_name(win.specialty_subtabs) == TAB
    assert win._space_sky_wanted is True, "the ask did not supersede it"
    host = win._specialty_rail_hosts.get(TAB)
    assert win._sky_panel.parentWidget() is host


def test_each_page_is_cached_on_its_own_clock(win, no_real_builds):
    """Three pages that rot at different rates: the dashboard is an
    instrument panel, the globe's fields are ~30-minute nowcasts, and the
    sky's drawing stays right for a day."""
    ages = {k: v["max_age"] for k, v in G.SpaceViewPanel.PAGES.items()}
    assert ages["swx"] < ages["globe"] < ages["sky"], ages
    panel = win._sky_panel
    panel.show_page("globe", force=True)
    panel.show_page("swx", force=True)
    n = len(_BUILDS)
    panel.show_page("globe")            # still fresh -> no rebuild
    assert len(_BUILDS) == n, "a fresh page was rebuilt"
    assert panel._kind == "globe"


def test_switching_pages_does_not_queue_three_builds(win, no_real_builds):
    from PyQt6.QtCore import QProcess
    panel = win._sky_panel
    panel._proc = QProcess(panel)
    try:
        n = len(_BUILDS)
        panel.show_page("globe", force=True)
        panel.show_page("swx", force=True)
        panel.show_page("sky", force=True)
        assert len(_BUILDS) == n, "a build started while one was running"
        assert panel._pending[0] == "sky", panel._pending
    finally:
        panel._proc = None


def test_the_location_box_does_not_move_a_global_page(win, no_real_builds):
    """The sky follows the Astro row's location; a globe of the whole planet
    and a page of time series do not, and re-aiming them on every keystroke
    would rebuild an 18 MB page for nothing."""
    panel = win._sky_panel
    panel.show_page("globe", force=True)
    n = len(_BUILDS)
    win.astro_loc.setText("KSEA")
    panel.aim()
    assert len(_BUILDS) == n, "the globe rebuilt for a location change"


# ---------------------------------------------------------------------------
# Keeping one -- the difference between a preview and a product
# ---------------------------------------------------------------------------
def test_a_page_can_be_kept_and_says_where_it_went(win, no_real_builds,
                                                   tmp_path, monkeypatch):
    """These are built into the preview scratch, which the sweep takes. The
    save is what turns one into a product, and it has to say where it put
    it — a greyed button alone leaves the reader hunting the output tree
    for a file they are not sure was written."""
    panel = win._sky_panel
    panel.show_page("globe", force=True)
    seen = {}

    def _fake_keep(path):
        seen["path"] = path
        return str(tmp_path / "space" / "20260909" / "space_astro_globe.html")

    monkeypatch.setattr(win, "_keep_preview", _fake_keep, raising=False)
    # `_bar.save` rather than a button of the panel's own: the three
    # standard controls are ProductBar's now, so every product surface
    # answers to the same name for the same button.
    assert panel._bar.save.isEnabled(), "nothing offered to save"
    panel._keep_clicked()
    assert seen.get("path"), "the keep was never called"
    assert panel._bar.save.text().startswith("✓")
    assert not panel._bar.save.isEnabled()
    assert "saved" in panel.status.text()
    assert str(tmp_path) in panel.status.text(), "it did not say where"


def test_saved_is_tracked_per_page(win, no_real_builds, monkeypatch):
    """Three separate products. Saving the dashboard says nothing about the
    globe, and a shared flag would tell the reader the globe was safe when
    it was still in the scratch."""
    panel = win._sky_panel
    monkeypatch.setattr(win, "_keep_preview", lambda p: "/tmp/x.html",
                        raising=False)
    panel.show_page("globe", force=True)
    panel._keep_clicked()
    assert panel._bar.save.text().startswith("✓")
    panel.show_page("swx", force=True)
    assert panel._bar.save.text().startswith("💾"), \
        "the dashboard inherited the globe's saved state"
    assert panel._bar.save.isEnabled()
    panel.show_page("globe")            # back to the kept one
    assert panel._bar.save.text().startswith("✓")


def test_a_rebuild_makes_it_savable_again(win, no_real_builds, monkeypatch):
    """A rebuild overwrites the file with a different hour, so what was
    saved is not what is on screen — "✓ Saved" would be describing a page
    that no longer exists."""
    panel = win._sky_panel
    monkeypatch.setattr(win, "_keep_preview", lambda p: "/tmp/x.html",
                        raising=False)
    panel.show_page("swx", force=True)
    panel._keep_clicked()
    assert panel._bar.save.text().startswith("✓")
    panel.show_page("swx", force=True)          # a new build of the same page
    assert panel._bar.save.text().startswith("💾"), \
        "a rebuilt page still claimed to be saved"


def test_a_failed_keep_does_not_claim_success(win, no_real_builds,
                                              monkeypatch):
    panel = win._sky_panel
    panel.show_page("sky", force=True)

    def _boom(path):
        raise OSError("the output folder is read-only")

    monkeypatch.setattr(win, "_keep_preview", _boom, raising=False)
    panel._keep_clicked()
    assert panel._bar.save.text().startswith("💾"), "it claimed to be saved"
    assert panel._bar.save.isEnabled()
    assert "could not save" in panel.status.text()


def test_nothing_to_save_before_anything_is_built(win):
    """The button must not offer to keep a page that does not exist."""
    panel = G.SpaceViewPanel(win)
    try:
        panel._sync_keep()
        assert not panel._bar.save.isEnabled()
    finally:
        panel.deleteLater()


# ---------------------------------------------------------------------------
# Enlarge -- reparented, never rebuilt
# ---------------------------------------------------------------------------
def test_enlarge_moves_the_panel_without_rebuilding(win, no_real_builds):
    """The page on screen, wherever the reader spun it to, and any build in
    flight are all state on this widget — so it travels, it does not get
    made again."""
    _goto(win)
    panel = win._sky_panel
    panel.show_page("sky", force=True)
    host = win._specialty_rail_hosts.get(TAB)
    n = len(_BUILDS)
    panel.pop_out()
    try:
        assert panel.popped_out
        assert panel.parentWidget() is not host
        assert len(_BUILDS) == n, "enlarging rebuilt the page"
        # and the picker still must not be sent into the host, which now
        # holds the stub the panel left behind
        assert win._space_sky_host(TAB) is True
    finally:
        panel.put_back()
    assert not panel.popped_out
    assert panel.parentWidget() is host, "it did not come back"
    assert len(_BUILDS) == n


def test_closing_the_enlarged_window_puts_it_back(win):
    from PyQt6.QtGui import QCloseEvent
    _goto(win)
    panel = win._sky_panel
    panel.pop_out()
    ev = QCloseEvent()
    panel.closeEvent(ev)
    assert not ev.isAccepted(), "the close was not intercepted"
    assert not panel.popped_out


def test_the_enlarged_window_says_what_it_is(win, no_real_builds):
    """A Qt window with no title takes the process name, so the enlarged
    sky announced itself to the window manager, the taskbar and the
    alt-tab list as "frostbyte_gui.py". It names the page and the spot."""
    _goto(win)
    panel = win._sky_panel
    panel.show_page("sky", location="KVPC", force=True)
    panel.pop_out()
    try:
        title = panel.windowTitle()
        assert title.startswith("FrostByte — Live Sky"), title
        assert "KVPC" in title, title
        assert ".py" not in title, title
    finally:
        panel.put_back()


def test_the_title_follows_the_page_and_the_observer(win, no_real_builds):
    """Three pages swap under ONE window and the sky moves with the
    location box, so a title set once on enlarge would be describing
    something that is no longer on screen."""
    _goto(win)
    panel = win._sky_panel
    panel.show_page("sky", location="KVPC", force=True)
    panel.pop_out()
    try:
        panel.show_page("globe", force=True)
        title = panel.windowTitle()
        assert "Aurora" in title, title
        # the globe is not over anywhere -- the spot must not linger
        assert "KVPC" not in title, title
        panel.show_page("sky", location="KSEA", force=True)
        assert "KSEA" in panel.windowTitle(), panel.windowTitle()
    finally:
        panel.put_back()


# ---------------------------------------------------------------------------
# Generate lands in the tab too -- the product window, docked
# ---------------------------------------------------------------------------
def _png(tmp_path, name="chart.png"):
    from PyQt6.QtGui import QImage
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(0x203040)
    p = tmp_path / name
    img.save(str(p))
    return str(p)


def test_a_generated_product_lands_in_the_tab(win, tmp_path):
    """Evan: "...bring that into the part of the GUI after you click on it in
    the side panel and produce it in the GUI." A product that arrives in a
    window you have to go and find is the same complaint the three pages
    had, and it gets the same answer."""
    _goto(win)
    win._route_preview_batch([_png(tmp_path)], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    host = win._specialty_rail_hosts.get(TAB)
    assert pw.docked, "the product opened as a window instead"
    assert pw.parentWidget() is host


def test_the_tabs_own_view_is_hidden_not_removed(win, tmp_path):
    """The sky panel holds a loaded page, a camera the reader spun and
    sometimes a build in flight. Taking it out of the layout to make room
    for a PNG would be paying a rebuild for a glance."""
    _goto(win)
    panel = win._sky_panel
    host = win._specialty_rail_hosts.get(TAB)
    win._route_preview_batch([_png(tmp_path, "a.png")], "Astro")
    QApplication.processEvents()
    assert panel.isHidden(), "the sky was left showing under the product"
    assert panel.parentWidget() is host, "the sky was evicted, not hidden"


def test_back_gives_the_slot_to_the_map_and_keeps_the_products(win, tmp_path):
    _goto(win)
    panel = win._sky_panel
    win._route_preview_batch([_png(tmp_path, "b.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    n = len(pw._slides)
    pw._back_to_host()
    QApplication.processEvents()
    assert not pw.docked
    assert not panel.isHidden(), "the map did not come back"
    assert len(pw._slides) == n, "going back threw the products away"


def test_clearing_the_deck_gives_the_slot_back(win, tmp_path):
    """An empty deck is not a blank window you can ignore — docked, it is a
    live view hidden behind "Products will appear here." Clear means "I am
    done with these", so the last slide leaving takes the deck with it, and
    a later empty surface() must not claim the slot again."""
    _goto(win)
    panel = win._sky_panel
    win._route_preview_batch([_png(tmp_path, "f.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and panel.isHidden()
    pw.clear_all()
    QApplication.processEvents()
    assert not pw.docked, "an empty deck kept the slot"
    assert not panel.isHidden(), "the map was left hidden under nothing"
    pw.surface()                        # nothing to show: claim nothing
    QApplication.processEvents()
    assert not pw.docked
    assert not panel.isHidden()


def test_closing_a_docked_product_gives_the_slot_back(win, tmp_path):
    """dock() hides the tab's own view to make room, so a plain hide on
    close would take the product off screen and leave NOTHING behind it —
    an empty page with the map sitting hidden underneath."""
    _goto(win)
    panel = win._sky_panel
    win._route_preview_batch([_png(tmp_path, "e.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and panel.isHidden()
    n = len(pw._slides)
    pw.close()
    QApplication.processEvents()
    assert not pw.docked
    assert not panel.isHidden(), "the tab was left blank"
    assert len(pw._slides) == n, "closing threw the deck away"


def test_enlarge_and_put_back_round_trip(win, tmp_path):
    _goto(win)
    host = win._specialty_rail_hosts.get(TAB)
    win._route_preview_batch([_png(tmp_path, "c.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    n = len(pw._slides)
    pw._toggle_dock()                   # -> its own window
    QApplication.processEvents()
    assert not pw.docked
    # The label it WEARS may be the glyph alone -- the bar drops its words in
    # a slot too narrow for them -- so the check is on the full label the
    # button is carrying, which is the thing that flipped.
    assert pw._bar_full[pw.dock_btn].startswith("⧉ Put back")
    pw._toggle_dock()                   # -> back to the tab
    QApplication.processEvents()
    assert pw.docked and pw.parentWidget() is host
    assert len(pw._slides) == n, "the round trip rebuilt the deck"


def test_a_tab_with_no_slot_keeps_its_window(win, tmp_path):
    """The whole of the fallback, and why this is one router rather than a
    pane per tab: a tab with nowhere to put a product gets the window it has
    always had."""
    assert _slotless_tab(win), \
        "every tab offers a slot, so the fallback cannot be exercised"
    assert win._view_host() is None
    pw = win._product_win
    pw._back_to_host()                  # start undocked
    win._route_preview_batch([_png(tmp_path, "d.png")], "elsewhere")
    QApplication.processEvents()
    assert not pw.docked, "it docked into a tab that has no slot"


def test_mesoanalysis_and_satrad_offer_a_slot_too(win):
    """The live instruments were the thing to check and they were already
    handled: the Satellite & Radar globe's tick opens with "a hidden pane
    fetches nothing", and the mesoanalysis overlay loop gates on its
    switches rather than on visibility (it already runs while the reader is
    on another tab, so a docked product is no different from a tab
    switch)."""
    for name, sub_attr, sub_name in (
            ("Mesoanalysis", "meso_subtabs", "Products"),
            ("Satellite & Radar", "satrad_subtabs", "Satellite"),
            ("Satellite & Radar", "satrad_subtabs", "Radar")):
        if not _main_tab(win, name):
            continue
        sub = getattr(win, sub_attr, None)
        assert sub is not None, sub_attr
        for i in range(sub.count()):
            if win._sub_tab_name(sub, i) == sub_name:
                sub.setCurrentIndex(i)
                QApplication.processEvents()
                break
        assert win._view_host() is not None, f"{name}/{sub_name}"


def test_the_meso_slot_is_the_products_page_from_either_sub_tab(win):
    """Evan: "we have a products tab for a reason. use it."

    The slot is the Products page's map half — the rail keeps the rows, the
    other half takes the chart, which is the shape a specialty rail already
    has. Browse hands out the same slot rather than its own: a run launched
    from the globe still finishes on the page for made things instead of on
    top of the earth it was launched from."""
    if not _main_tab(win, "Mesoanalysis"):
        pytest.skip("no Mesoanalysis tab")
    sub = getattr(win, "meso_subtabs", None)
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    for want in ("Browse", "Products"):
        if want not in names:
            pytest.skip(f"no {want} sub-tab")
        sub.setCurrentIndex(names.index(want))
        QApplication.processEvents()
        assert win._view_host() is win._meso_map_host, want


def test_a_tab_with_no_view_keeps_its_window(win):
    # "Preview" used to be on this list and is gone. This test never
    # noticed: the names were behind an `if _main_tab(...)` that skipped
    # any tab it could not find, so a tab could vanish and the loop would
    # quietly test one fewer. The two tests that asserted Preview outright
    # are the ones that reported the rename, which is the argument for
    # asserting rather than skipping.
    for name in ("State Maps", "Utilities"):
        assert _main_tab(win, name), name
        assert win._view_host() is None, name


def test_a_product_launched_from_browse_lands_on_products(win, tmp_path):
    """It docks in the Products half AND that sub-tab comes up — a run that
    finished behind a page nobody is looking at is a run that vanished. The
    globe keeps its own page throughout."""
    if not _main_tab(win, "Mesoanalysis"):
        pytest.skip("no Mesoanalysis tab")
    sub = getattr(win, "meso_subtabs", None)
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    if "Browse" not in names or "Products" not in names:
        pytest.skip("no Browse/Products sub-tabs")
    browse = sub.widget(names.index("Browse"))
    sub.setCurrentIndex(names.index("Browse"))
    QApplication.processEvents()
    host = win._view_host()
    assert host is win._meso_map_host
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and pw.parentWidget() is host
    assert win._sub_tab_name(sub) == "Products", "the run finished off-screen"
    meso = getattr(win, "_meso", None)
    if meso is not None:
        assert meso.parentWidget() is browse, "the deck took the globe's page"
        assert not meso.isHidden(), "the globe was hidden for a chart"
    pw._back_to_host()                  # leave the tab as we found it
    sub.setCurrentIndex(names.index("Browse"))
    QApplication.processEvents()


def test_every_route_to_the_product_window_docks(win, tmp_path):
    """FOUR WAYS A RUN REACHES THAT WINDOW, and the first cut taught only
    one of them to dock -- so a Sun Map, which renders in process and comes
    through show_pages, still popped a window while the identical product
    from a static run landed in the tab. They all go through surface() now.
    """
    _goto(win)
    host = win._specialty_rail_hosts.get(TAB)
    pw = win._product_window()

    # 1. static PNGs
    pw._back_to_host()
    win._route_preview_batch([_png(tmp_path, "r1.png")], "static")
    QApplication.processEvents()
    assert pw.docked and pw.parentWidget() is host, "static run popped out"

    # 2. an in-process run's live figures -- the Sun Map path
    pw._back_to_host()
    QApplication.processEvents()
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    class _P:
        def __init__(s):
            s.title = "Day/Night World Map"
            s.fig = Figure()
            s.panels = None

    pw.show_pages([_P()], "astro · sunmap", product="astro")
    QApplication.processEvents()
    assert pw.docked and pw.parentWidget() is host, \
        "the live-figure path popped a window"

    # 3. an --animate run's loop
    pw._back_to_host()
    QApplication.processEvents()
    frames = tmp_path / "frames"
    frames.mkdir()
    _png(frames, "f0.png")
    win._on_anim_result(str(frames), 1, 8, "", "", "loop")
    QApplication.processEvents()
    assert pw.docked, "the animation path popped a window"

    # 4. the ⧉ Products reopen button
    pw._back_to_host()
    QApplication.processEvents()
    win._reopen_last_products()
    QApplication.processEvents()
    assert pw.docked, "reopening popped a window"
    pw._back_to_host()


def test_surface_leaves_a_docked_window_where_it_is(win, tmp_path):
    """A run finishing while the reader is on a tab with no slot must not
    yank the products out of the tab they are already docked in and float
    them over it."""
    _goto(win)
    win._route_preview_batch([_png(tmp_path, "s1.png")], "one")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked
    assert _slotless_tab(win), \
        "every tab offers a slot, so the fallback cannot be exercised"
    assert win._view_host() is None
    pw.surface()
    assert pw.docked, "it was yanked out of the tab it was docked in"


# ---------------------------------------------------------------------------
# Generate, moved out from under the rail
# ---------------------------------------------------------------------------
def test_the_rows_no_longer_carry_their_own_generate(win):
    """Evan: "I don't need a confusing Generate button anymore in the
    sidebar." A Generate in the rail is a button whose result appears
    somewhere else."""
    _goto(win)
    from PyQt6.QtWidgets import QPushButton
    rows = win._run_rows.get(TAB) or []
    assert rows, "no rows were registered"
    for row, label, _fn, _gate in rows:
        strays = [b for b in row.findChildren(QPushButton)
                  if b.text().strip() == "Generate"]
        assert not strays, f"{label} still has a Generate in the rail"


def test_one_generate_under_the_display_says_what_it_runs(win):
    _goto(win)
    btn = win._run_btns[TAB]
    bar, _lay = win._specialty_action_bars[TAB]
    assert not bar.isHidden(), "the action bar never showed"
    rows = win._run_rows[TAB]
    for i, (_row, label, _fn, _gate) in enumerate(rows):
        win._set_active_run_row(TAB, i)
        assert btn.text() == "⟳ Generate " + label, btn.text()


def test_clicking_a_row_points_the_button_at_it(win):
    """Clicking anywhere in a row makes it the active one — that is the
    whole of the selection, and it must never eat the click, or the fields
    inside the row would stop working."""
    from PyQt6.QtCore import QEvent, QPointF, Qt as _Qt
    from PyQt6.QtGui import QMouseEvent
    _goto(win)
    rows = win._run_rows[TAB]
    target = len(rows) - 1
    row = rows[target][0]
    ev = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(4, 4),
                     _Qt.MouseButton.LeftButton, _Qt.MouseButton.LeftButton,
                     _Qt.KeyboardModifier.NoModifier)
    consumed = win.eventFilter(row, ev)
    assert consumed is False, "the row swallowed the click"
    assert win._active_run_row[TAB] == target
    assert win._run_btns[TAB].text().endswith(rows[target][1])


def test_the_active_row_is_the_only_one_marked(win):
    _goto(win)
    rows = win._run_rows[TAB]
    win._set_active_run_row(TAB, 2)
    marked = [i for i, (row, _l, _f, _g) in enumerate(rows)
              if row.property("activeRow")]
    assert marked == [2], marked


def test_the_button_runs_the_active_rows_handler(win, monkeypatch):
    _goto(win)
    rows = win._run_rows[TAB]
    fired = []
    patched = [(r, l, (lambda i=i: fired.append(i)), None)
               for i, (r, l, _f, _g) in enumerate(rows)]
    monkeypatch.setitem(win._run_rows, TAB, patched)
    for i in range(len(patched)):
        win._set_active_run_row(TAB, i)
        win._run_active_row(TAB)
    assert fired == list(range(len(patched))), fired


def test_the_generate_bar_is_not_something_a_product_covers(win, tmp_path):
    """dock() hides the other occupants of what it is put into, so the bar
    lives OUTSIDE the view — a product must not be able to cover the control
    that makes the next one."""
    _goto(win)
    bar, _lay = win._specialty_action_bars[TAB]
    win._route_preview_batch([_png(tmp_path, "cover.png")], "Astro")
    QApplication.processEvents()
    assert win._product_win.docked
    assert not bar.isHidden(), "the product covered the Generate bar"
    win._product_win._back_to_host()


# ---------------------------------------------------------------------------
# Rule 5 -- not during construction
# ---------------------------------------------------------------------------
def test_nothing_is_built_before_the_window_is_up(win, monkeypatch):
    """The gate the storm globe uses, on the sky too: _apply_specialty_mode
    fires while the sub-tab strip is still being filled."""
    monkeypatch.setattr(win, "_globe_tab_ready", False, raising=False)
    monkeypatch.setattr(win, "_space_view_ready", False, raising=False)
    assert win._space_sky_host(TAB) is False


def test_a_button_does_not_arm_the_tropical_globe(win, monkeypatch):
    """Both gates mean "the launcher has finished constructing", and a
    button press proves it — but they are separate on purpose. Arming the
    shared one here would build an 18 MB storm globe on the next visit to
    Tropical as a side effect of a Space & Astro click."""
    monkeypatch.setattr(win, "_globe_tab_ready", False, raising=False)
    monkeypatch.setattr(win, "_space_view_ready", False, raising=False)
    win.on_run_space_dash()
    QApplication.processEvents()
    assert win._space_view_ready is True
    assert win._globe_tab_ready is False, "the tropical globe was armed"


def test_only_space_and_astro_gets_it(win):
    for other in ("Climate", "Tropical", "Aviation", "Snow"):
        assert win._space_sky_host(other) is False


# ---------------------------------------------------------------------------
# The Astro row's Date and Time boxes
#
# They are the same two line-edits the poster and the Sun Map run on, and the
# sky was the one product in the row that ignored them -- it built for now
# whatever was typed. Beside a location box that works, that reads as a
# broken control rather than an unimplemented one.
# ---------------------------------------------------------------------------
def test_the_date_and_time_boxes_reach_the_builder(win, no_real_builds):
    """What the panel hands the build process. The parsing is the builder's
    (through astro.local_when, so there is one rule); the panel's whole job
    is to pass the two boxes along, and it passes only the ones that are
    filled -- the extras are classified by shape, so a time with no date
    needs no placeholder."""
    panel = win._sky_panel
    win.astro_date.setText("20280722")
    win.astro_time.setText("14:00")
    try:
        panel.show_page("sky", force=True)
        assert panel._want_when == ("20280722", "14:00"), panel._want_when
        win.astro_date.setText("")
        panel.show_page("sky", force=True)
        assert panel._want_when == ("", "14:00"), panel._want_when
    finally:
        win.astro_date.setText("")
        win.astro_time.setText("")


def test_typing_a_date_rebuilds_the_sky(win, no_real_builds):
    """The bug this fixes, stated as a test. The page already on screen was
    built for now, at the same spot, inside its freshness window -- so
    without the instant in what "the same page" means, asking for a date
    hands back the page that is already there and nothing happens."""
    panel = win._sky_panel
    win.astro_date.setText("")
    win.astro_time.setText("")
    try:
        panel.show_page("sky", force=True)
        n = len(_BUILDS)
        panel.show_page("sky")                 # nothing moved -> no rebuild
        assert len(_BUILDS) == n, "a fresh page was rebuilt"
        win.astro_date.setText("20280722")
        panel.show_page("sky")                 # a different instant
        assert len(_BUILDS) == n + 1, "the date did not reach the page"
    finally:
        win.astro_date.setText("")
        win.astro_time.setText("")


def test_a_page_built_for_a_date_does_not_go_stale(win, no_real_builds):
    """max_age is about how far "now" has drifted off the rail. A page
    centred on an afternoon in 2028 has no now in it to drift, so an hour
    at the desk must not silently rebuild it."""
    panel = win._sky_panel
    win.astro_date.setText("20280722")
    try:
        panel.show_page("sky", force=True)
        panel._built["sky"]["at"] -= 10 * 3600      # long past max_age
        n = len(_BUILDS)
        panel.show_page("sky")
        assert len(_BUILDS) == n, "an explicit date was rebuilt for age"
    finally:
        win.astro_date.setText("")


def test_the_globe_and_the_dashboard_have_no_local_clock(win, no_real_builds):
    """Same reasoning as the location box: the two whole-planet pages do not
    follow the Astro row, so a date typed there must not rebuild them."""
    panel = win._sky_panel
    win.astro_date.setText("")
    try:
        panel.show_page("globe", force=True)
        n = len(_BUILDS)
        win.astro_date.setText("20280722")
        panel.show_page("globe")
        assert len(_BUILDS) == n, "the globe rebuilt for a date"
    finally:
        win.astro_date.setText("")


# ---------------------------------------------------------------------------
# A page's own errors reach the Engine log.
#
# The live sky lost its ground, its planets and its compass to one refused
# gradient stop, and nothing anywhere said so: QWebEnginePage drops console
# output unless a subclass asks for it. make_web_view's page asks, and an
# error lands at WARNING with the page and line, so the next "the X doesn't
# appear at times" comes with a stack instead of a screenshot.
# ---------------------------------------------------------------------------
def test_a_page_error_reaches_the_engine_log(win, caplog):
    """The panel's OWN page, not a hand-made one and not the override
    called by hand: the engine has to dispatch the virtual, the level has
    to map, and the same failure every frame has to land in the log once.

    Driving the page the tab already owns is also what keeps this test from
    leaving an orphan behind -- a QWebEnginePage that outlives the shared
    profile takes the interpreter down at exit."""
    import logging
    from PyQt6.QtCore import QEventLoop, QTimer
    _goto(win)
    panel = win._sky_panel
    page = panel._page
    assert isinstance(page, G._FBWebPage), \
        "the tab's page is not the one that logs"
    html = ("<html><body><script>"
            "console.error('live sky: the bodies layer failed and was skipped');"
            "console.error('live sky: the bodies layer failed and was skipped');"
            "console.info('chatter');"
            "console.error('a second, different failure');"
            "</script></body></html>")
    with caplog.at_level(logging.DEBUG):
        loop = QEventLoop()
        panel._view.loadFinished.connect(lambda _ok: loop.quit())
        QTimer.singleShot(15000, loop.quit)
        page.setHtml(html)
        loop.exec()
        # console output arrives on the render process's own clock; give it
        # a few turns after the load has finished
        t = QTimer(); t.setSingleShot(True); t.timeout.connect(loop.quit)
        t.start(600); loop.exec()
    warn = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warn) == 2, warn
    assert "bodies layer failed" in warn[0] and "page:1" in warn[0], warn
    assert "second, different failure" in warn[1], warn
    # the repeat and the narration stay out of the way, but are still traced
    debug = [r.getMessage() for r in caplog.records if r.levelno == logging.DEBUG]
    assert any("bodies layer failed" in m for m in debug), debug
    assert any("chatter" in m for m in debug), debug


# ---------------------------------------------------------------------------
# What the panel does when a build ends badly, lands late, or is asked for
# again -- the three ways the tab could show one thing and say another.
# ---------------------------------------------------------------------------
def test_a_killed_builder_is_reported_not_dereferenced(win, tmp_path):
    """A process that is KILLED emits errorOccurred (Crashed) and then
    finished(). The first must leave the guard alone -- or the second finds
    the process already released and dereferences None inside a Qt slot,
    which is an abort. fb_limits' memory kill is SIGKILL, so this is the
    ordinary end of a build that outgrows its lane."""
    _goto(win)
    panel = win._sky_panel
    panel._proc = QProcess(panel)
    panel._pending = None
    panel._out = ""
    panel._failed_to_start(QProcess.ProcessError.Crashed)
    assert panel._proc is not None, "a crash released the guard early"
    panel._done(9, "sky", str(tmp_path), QProcess.ExitStatus.CrashExit)
    assert panel._proc is None
    assert "killed" in panel.status.text(), panel.status.text()
    # the other order -- FailedToStart released it, then finished() arrived
    # anyway on some platform -- must not raise either
    panel._done(0, "sky", str(tmp_path), QProcess.ExitStatus.NormalExit)
    assert "failed" in panel.status.text(), panel.status.text()


def test_a_finished_build_lands_only_on_the_page_still_asked_for(win, tmp_path):
    """Click Space weather, then Live Sky while it builds: the sky is on
    screen when the dashboard finishes. The dashboard is KEPT for its next
    ask, not put over the sky the reader is looking at."""
    _goto(win)
    panel = win._sky_panel
    out = tmp_path / "space"
    out.mkdir()
    (out / "space_wx.html").write_text("<html></html>")
    loads = []
    real = panel._load
    panel._load = lambda *a: loads.append(a[1])
    try:
        panel._kind = "sky"
        panel._proc = None
        panel._want = None
        panel._out = ""
        panel._done(0, "swx", str(out), QProcess.ExitStatus.NormalExit)
    finally:
        panel._load = real
    assert loads == [], "a build for the dashboard landed over the sky"
    assert panel._built["swx"]["path"] == str(out / "space_wx.html")
    # and the page it WAS still asked for lands
    panel._load = lambda *a: loads.append(a[1])
    try:
        panel._kind = "swx"
        panel._done(0, "swx", str(out), QProcess.ExitStatus.NormalExit)
    finally:
        panel._load = real
    assert loads == ["swx"]


def test_arriving_again_does_not_reload_an_unchanged_page(win, tmp_path):
    """setUrl on the same file is a full reload -- camera, mode, clock and
    selection back to where the page opens -- and arriving at the tab asks
    for the sky every time. A page unchanged on disk since it was handed to
    the view is left exactly as the reader left it; a rebuilt one (new
    mtime) is loaded."""
    import os
    import time as _time
    _goto(win)
    panel = win._sky_panel
    page = tmp_path / "live_sky.html"
    page.write_text("<html>one</html>")
    panel.aim("KVPC", force=True)              # the stub records a build
    rec = panel._built["sky"]
    rec["path"] = str(page)
    rec["at"] = _time.time()
    calls = []
    real = panel._view.setUrl
    panel._view.setUrl = lambda u: calls.append(u.toLocalFile())
    try:
        panel._loaded = None
        panel.aim("KVPC")                      # cached, and not on screen yet
        assert calls == [str(page)], calls
        panel.aim("KVPC")                      # cached, and on screen: no reload
        assert calls == [str(page)], calls
        # rebuilt on disk: a new document, so it is loaded
        page.write_text("<html>two</html>")
        os.utime(str(page), (rec["at"] + 5, rec["at"] + 5))
        panel.aim("KVPC")
        assert calls == [str(page), str(page)], calls
    finally:
        panel._view.setUrl = real


def test_a_pinned_sky_says_so_on_the_qt_side(win):
    """The Astro row's Date box is restored from the last session like every
    other picker, so a date typed once pins the tab's opening sky on every
    launch. The page's rail says 'built ...'; the panel's status line and
    the window title say it too, and name the boxes."""
    _goto(win)
    panel = win._sky_panel
    win.astro_date.setText("20260930")
    win.astro_time.setText("")
    try:
        panel.aim("KVPC", force=True)
        assert "pinned to 20260930" in panel.status.text(), panel.status.text()
        assert "Astro row" in panel.status.text()
        assert "pinned to 20260930" in panel.windowTitle(), panel.windowTitle()
    finally:
        win.astro_date.setText("")
    panel.aim("KVPC", force=True)
    assert "pinned" not in panel.status.text(), panel.status.text()
    assert "pinned" not in panel.windowTitle(), panel.windowTitle()


def test_arriving_re_checks_the_page_that_is_showing(win):
    """The globe and the dashboard have freshness windows too, and nothing
    ever asked: a dashboard left up was never rebuilt however old it got.
    Arriving at the tab asks about whichever page is showing; a fresh one
    is left alone, a stale one is rebuilt."""
    import time as _time
    _goto(win)
    panel = win._sky_panel
    panel.show_page("swx", force=True)             # the stub records a build
    assert panel._kind == "swx"
    n = len(_BUILDS)
    panel.aim("KVPC")                              # fresh: nothing happens
    assert len(_BUILDS) == n, _BUILDS[n:]
    panel._built["swx"]["at"] = _time.time() - panel.PAGES["swx"]["max_age"] - 5
    panel.aim("KVPC")                              # stale: rebuilt in place
    assert len(_BUILDS) == n + 1 and _BUILDS[-1][0] == "swx", _BUILDS[n:]
    assert panel._kind == "swx"
    # and the status line says when the page on screen was built
    assert "built " in panel.status.text() and "Z" in panel.status.text(), \
        panel.status.text()
    panel.show_page("sky", force=True)
