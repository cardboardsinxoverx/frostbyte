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
            "when": tuple(getattr(self, "_want_when", ("", ""))),
            "loc": loc}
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


def _slot(win):
    """The one slot a product may land in: the Preview tab's.

    This was _slotless_tab, which walked the strip looking for a tab that
    offered nowhere to dock -- back when where a product landed depended on
    which tab was in front. Nothing is slotless now because nothing has a
    slot of its own: every tab routes here.
    """
    return getattr(win, "_preview_view", None)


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


def test_two_saves_the_same_day_do_not_overwrite_each_other(win, tmp_path,
                                                           monkeypatch):
    """Every build of a page is the same file in the scratch
    (space/<YYYYMMDD>/space_astro_globe.html), and Save copied it to the
    same place in the output tree -- so the evening's globe replaced the
    morning's, and a sky over one airport replaced the sky over another,
    without a word. The kept copy is named for what it is: the place and
    any pinned Date/Time for the sky, and the UTC time it was built."""
    panel = win._sky_panel
    prev, out = tmp_path / "preview", tmp_path / "output"
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(G.fb_paths, "OUTPUT_DIR", str(out))
    # the real copy, not a double: what lands where IS the question
    monkeypatch.setattr(win, "_keep_preview",
                        G.WeatherLauncherApp._keep_preview, raising=False)
    day = prev / "space" / "20260917"
    day.mkdir(parents=True)
    built_0300 = 1789614000.0                    # 2026-09-17 0300Z
    globe = day / "space_astro_globe.html"
    for text, at in (("<html>morning</html>", built_0300),
                     ("<html>evening</html>", built_0300 + 15 * 3600)):
        globe.write_text(text)                   # the rebuild overwrites it
        panel._built["globe"] = {"path": str(globe), "at": at, "for": None,
                                 "when": ("", "")}
        panel._kept.discard("globe")
        panel._kind = "globe"
        panel._keep_clicked()
    landed = sorted(p.name for p in (out / "space" / "20260917").iterdir())
    kept = {p.name: p.read_text()
            for p in (out / "space" / "20260917").glob("*.html")}
    assert sorted(kept.values()) == ["<html>evening</html>",
                                     "<html>morning</html>"], kept
    assert "space_astro_globe_0300Z.html" in kept, kept
    # THE PICTURE IS THE PRODUCT, and the page rides beside it under the same
    # stem: the deck shows what was on screen, not a second live sky to pan.
    assert landed == ["space_astro_globe_0300Z.html",
                      "space_astro_globe_0300Z.png",
                      "space_astro_globe_1800Z.html",
                      "space_astro_globe_1800Z.png"], landed
    # and nothing is left behind in the scratch but the build itself
    assert [p.name for p in day.iterdir()] == ["space_astro_globe.html"]

    # the sky's name carries the place and the pinned instant
    sky = day / "live_sky.html"
    sky.write_text("<html>sky</html>")
    panel._built["sky"] = {"path": str(sky), "at": built_0300, "for": None,
                           "when": ("20260930", "14:00")}
    panel._kept.discard("sky")
    panel._kind = "sky"
    panel._shown_at = "KVPC (Cartersville Airport)"
    panel._keep_clicked()
    assert (out / "space" / "20260917" /
            "live_sky_KVPC_Cartersville_Airport_for_20260930_1400_0300Z.html"
            ).read_text() == "<html>sky</html>"
    assert "saved" in panel.status.text(), panel.status.text()


def test_a_failed_build_leaves_save_on_the_page_on_screen(win, tmp_path,
                                                          monkeypatch):
    """show_page points the panel at the page it is BUILDING. When that
    build failed -- every Space & Astro feed down, say -- the old page stayed
    on screen while Save, Now and the title went on naming the one that
    failed: Save copied an older globe into the output tree, or did nothing
    at all. They come back to the page that is showing."""
    _goto(win)
    panel = win._sky_panel
    panel.show_page("sky", force=True)             # the sky is on screen
    sky_path = panel._built["sky"]["path"]
    panel._built.pop("globe", None)
    # the globe is asked for, and its build fails
    panel._kind = "globe"
    panel._proc = QProcess(panel)
    panel._pending = None
    panel._want = None
    panel._out = "RuntimeError: no Space & Astro feed answered\n"
    panel._done(1, "globe", str(tmp_path), QProcess.ExitStatus.NormalExit)
    assert "failed" in panel.status.text(), panel.status.text()
    assert panel._kind == "sky"
    assert panel.windowTitle().startswith("FrostByte — Live Sky"), \
        panel.windowTitle()
    assert panel._bar.save.isEnabled(), "the sky on screen cannot be saved"
    seen = []
    monkeypatch.setattr(win, "_keep_preview",
                        lambda p: seen.append(p) or "/tmp/x.html", raising=False)
    panel._keep_clicked()
    # the capture of the page ON SCREEN, named for it (the page itself rides
    # along as the sidecar of the same stem)
    assert seen == [os.path.splitext(sky_path)[0] + ".png"], seen
    # and the same for a build that never starts
    panel._kept.discard("sky")
    panel._kind = "swx"
    panel._proc = QProcess(panel)
    panel._failed_to_start()
    assert panel._kind == "sky"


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
# Generate lands on the Preview tab -- the product window, docked there
# ---------------------------------------------------------------------------
def _png(tmp_path, name="chart.png"):
    from PyQt6.QtGui import QImage
    img = QImage(64, 48, QImage.Format.Format_RGB32)
    img.fill(0x203040)
    p = tmp_path / name
    img.save(str(p))
    return str(p)


def test_a_generated_product_lands_on_the_preview_tab(win, tmp_path):
    """Evan, 2026-09-14, on a city forecast poster docked in Specialty Plots ›
    Tropical: "please bring back my preview tab. this shouldn't be showing up
    in the specialty tab under the tropical section."

    A product still arrives somewhere you are looking rather than in a window
    you have to go and find -- that part was right. What was wrong was WHICH
    somewhere: the tab you happened to be standing on when the run finished,
    which says nothing about the run."""
    _goto(win)
    win._route_preview_batch([_png(tmp_path)], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked, "the product opened as a window instead"
    assert pw.parentWidget() is _slot(win)
    assert win._tab_name(win.tabs.currentIndex()) == "Preview", \
        "the run finished on a tab nobody was looking at"


def test_the_launching_tab_keeps_its_own_view(win, tmp_path):
    """THE WHOLE OF THE COMPLAINT, from the other side.

    The sky panel holds a loaded page, a camera the reader spun and sometimes
    a build in flight, and docking a chart over it hid every bit of that to
    show a PNG that had nothing to do with it. Now nothing is hidden: the
    product went somewhere else."""
    _goto(win)
    panel = win._sky_panel
    host = win._specialty_rail_hosts.get(TAB)
    win._route_preview_batch([_png(tmp_path, "a.png")], "Astro")
    QApplication.processEvents()
    assert panel.parentWidget() is host, "the sky was evicted"
    assert not panel.isHidden(), "the sky was hidden for a product again"
    assert win._product_win.parentWidget() is not host


def test_there_is_no_map_to_hand_back(win, tmp_path):
    """← Map hands a tab its own view back, and the Preview tab has no other
    view -- the slot is the products' own. So the button is not offered
    there: pressing it would blank the tab it is sitting on."""
    _goto(win)
    win._route_preview_batch([_png(tmp_path, "b.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked
    assert pw.back_btn.isHidden(), \
        "← Map was offered on the tab that IS the products' home"


def test_clearing_the_deck_gives_the_slot_back(win, tmp_path):
    """Clear means "I am done with these", so the last slide leaving takes
    the deck with it and the tab goes back to saying products will appear
    here -- rather than an inch of dead buttons over nothing. A later empty
    surface() must not claim the slot again either."""
    _goto(win)
    empty = win.preview_empty
    win._route_preview_batch([_png(tmp_path, "f.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and empty.isHidden()
    pw.clear_all()
    QApplication.processEvents()
    assert not pw.docked, "an empty deck kept the slot"
    assert not empty.isHidden(), "the tab was left blank"
    pw.surface()                        # nothing to show: claim nothing
    QApplication.processEvents()
    assert not pw.docked
    assert not empty.isHidden()


def test_closing_a_docked_product_gives_the_slot_back(win, tmp_path):
    """dock() hides what is already in the slot to make room, so a plain hide
    on close would take the product off screen and leave NOTHING behind it —
    an empty page with the placeholder sitting hidden underneath."""
    _goto(win)
    empty = win.preview_empty
    win._route_preview_batch([_png(tmp_path, "e.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and empty.isHidden()
    n = len(pw._slides)
    pw.close()
    QApplication.processEvents()
    assert not pw.docked
    assert not empty.isHidden(), "the tab was left blank"
    assert len(pw._slides) == n, "closing threw the deck away"


def test_enlarge_and_put_back_round_trip(win, tmp_path):
    _goto(win)
    host = _slot(win)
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


def test_closing_the_enlarged_deck_puts_it_back(win, tmp_path):
    """The window's ✕ (or Esc) on an enlarged deck is ⧉ Put back, not a
    hide: a hide left the Preview tab saying products will appear here over
    a deck that still held them, with no way back short of another run."""
    _goto(win)
    host = _slot(win)
    win._route_preview_batch([_png(tmp_path, "d.png")], "Astro")
    QApplication.processEvents()
    pw = win._product_win
    n = len(pw._slides)
    pw._toggle_dock()                   # -> its own window
    QApplication.processEvents()
    assert not pw.docked
    pw.close()
    QApplication.processEvents()
    assert pw.docked and pw.parentWidget() is host, \
        "closing the enlarged deck did not bring it home"
    assert win.preview_empty.isHidden()
    assert len(pw._slides) == n


def test_every_tab_routes_to_the_same_slot(win):
    """No tab decides where a product goes any more, so it does not matter
    which one the reader is standing on when a run reports."""
    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        QApplication.processEvents()
        assert win._view_host() is _slot(win), win._tab_name(i)


def test_the_window_is_the_fallback_until_the_tab_exists(win, tmp_path,
                                                         monkeypatch):
    """What is LEFT of the fallback. It used to be a tab that offered no slot,
    of which the app had several; now the only way to have nowhere to dock is
    for the Preview tab not to be built yet, and a product reported then opens
    the window it has always had rather than going nowhere."""
    pw = win._product_win
    pw._back_to_host()                  # start undocked
    monkeypatch.delattr(win, "_preview_view", raising=False)
    assert win._view_host() is None
    win._route_preview_batch([_png(tmp_path, "d.png")], "elsewhere")
    QApplication.processEvents()
    assert not pw.docked, "it docked with no slot on offer"


def test_no_tab_keeps_a_slot_of_its_own(win):
    """The live instruments used to take a docked product as one more
    occupant of a slot they already swapped by visibility -- the Satellite &
    Radar pages take turns between picker, globe and NEXRAD browser, and the
    Mesoanalysis Products half took the chart beside the rows that made it.
    None of them takes one now, and the registry says so: one entry."""
    for name, sub_attr, sub_name in (
            ("Mesoanalysis", "meso_subtabs", "Global Analysis"),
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
        assert win._view_host() is _slot(win), f"{name}/{sub_name}"
    assert list(win._view_hosts) == ["Preview"], win._view_hosts


def test_the_meso_products_half_keeps_its_region_picker(win, tmp_path):
    """That half held the docked deck for a while, which meant Generate
    covered the region picker with the chart it had just made and ← Map was
    how you got the picker back. Neither happens now."""
    if not _main_tab(win, "Mesoanalysis"):
        pytest.skip("no Mesoanalysis tab")
    host = getattr(win, "_meso_map_host", None)
    if host is None:
        pytest.skip("no region map half")
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.parentWidget() is not host, "the chart took the picker's half"
    assert not host.isHidden(), "the picker was hidden for a chart"


def test_a_run_launched_from_browse_leaves_the_globe_alone(win, tmp_path):
    """It docks on Preview AND that tab comes up — a run that finished behind
    a page nobody is looking at is a run that vanished. The globe keeps its
    own page, unhidden, throughout: it is not what a finished run covers."""
    if not _main_tab(win, "Mesoanalysis"):
        pytest.skip("no Mesoanalysis tab")
    sub = getattr(win, "meso_subtabs", None)
    names = [win._sub_tab_name(sub, i) for i in range(sub.count())]
    if "Global Analysis" not in names:
        pytest.skip("no Browse sub-tab")
    browse = sub.widget(names.index("Global Analysis"))
    sub.setCurrentIndex(names.index("Global Analysis"))
    QApplication.processEvents()
    win._route_preview_batch([_png(tmp_path, "meso.png")], "500 mb")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked and pw.parentWidget() is _slot(win)
    assert win._tab_name(win.tabs.currentIndex()) == "Preview", \
        "the run finished off-screen"
    assert win._sub_tab_name(sub) == "Global Analysis", "the meso sub-tab was moved"
    meso = getattr(win, "_meso", None)
    if meso is not None:
        assert meso.parentWidget() is browse, "the deck took the globe's page"
        assert not meso.isHidden(), "the globe was hidden for a chart"
    pw._back_to_host()                  # leave the deck as we found it


def test_every_route_to_the_product_window_docks(win, tmp_path):
    """FOUR WAYS A RUN REACHES THAT WINDOW, and the first cut taught only
    one of them to dock -- so a Sun Map, which renders in process and comes
    through show_pages, still popped a window while the identical product
    from a static run landed in the tab. They all go through surface() now.
    """
    _goto(win)
    host = _slot(win)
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


def test_surface_leaves_a_docked_window_where_it_is(win, tmp_path,
                                                    monkeypatch):
    """A run finishing with no slot on offer must not yank the products out
    of the slot they are already docked in and float them over it."""
    _goto(win)
    win._route_preview_batch([_png(tmp_path, "s1.png")], "one")
    QApplication.processEvents()
    pw = win._product_win
    assert pw.docked
    monkeypatch.delattr(win, "_preview_view", raising=False)
    assert win._view_host() is None
    pw.surface()
    assert pw.docked, "it was yanked out of the slot it was docked in"


# ---------------------------------------------------------------------------
# Generate: one per product, and one under the display
# ---------------------------------------------------------------------------
def test_every_row_carries_its_own_generate(win):
    """The rows have their buttons back (Evan, 2026-09-17: "generate
    buttons, for each thing"). The bar under the display stays — it is the
    one Generate that scrolling can never hide — but a product you can SEE
    must be runnable from beside its own controls."""
    _goto(win)
    from PyQt6.QtWidgets import QPushButton
    rows = win._run_rows.get(TAB) or []
    assert rows, "no rows were registered"
    missing = [label for row, label, _fn, _gate in rows
               if not [b for b in row.findChildren(QPushButton)
                       if b.text().strip() == "Generate" and not b.isHidden()]]
    assert not missing, f"no Generate in the rail for: {missing}"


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
    """The bar lives OUTSIDE the rail's view, which is what kept it clear
    while products still docked into these tabs. They no longer do, so this
    now holds for the whole rail — but the bar is the one part of it that was
    never allowed to be covered, and it stays asserted."""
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
        assert "Astronomy Date/Time" in panel.status.text()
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


def test_save_from_the_enlarged_window_lands_where_it_can_be_seen(
        win, tmp_path, monkeypatch):
    """Save from the ENLARGED sky docked the capture on Preview and raised
    that tab -- inside the launcher, which the enlarged window (a child of
    it, so always above it) was covering. The product landed and nobody
    could see it. The enlarged window steps aside for the launcher now."""
    prev, out = tmp_path / "preview", tmp_path / "output"
    monkeypatch.setattr(G, "PREVIEW_ROOT", str(prev))
    monkeypatch.setattr(G.fb_paths, "OUTPUT_DIR", str(out))
    monkeypatch.setattr(win, "_keep_preview",
                        G.WeatherLauncherApp._keep_preview, raising=False)
    _goto(win)
    win.show()
    panel = win._sky_panel
    day = prev / "space" / "20260917"
    day.mkdir(parents=True)
    sky = day / "live_sky.html"
    sky.write_text("<html>sky</html>")
    panel._built["sky"] = {"path": str(sky), "at": time.time(), "for": None,
                           "when": ("", "")}
    panel._kept.discard("sky")
    panel._kind = "sky"
    panel.pop_out()
    try:
        panel.setGeometry(win.frameGeometry())      # covering the launcher
        QApplication.processEvents()
        panel._keep_clicked()
        QApplication.processEvents()
        pw = win._product_win
        assert pw._slides and pw._slides[-1].path.endswith(".png"), \
            "the save never reached the deck"
        assert pw.docked
        assert win._tab_name(win.tabs.currentIndex()) == "Preview"
        assert panel.isMinimized(), \
            "the enlarged sky still sits over the Preview tab"
    finally:
        panel.showNormal()
        panel.put_back()
        QApplication.processEvents()


# ---------------------------------------------------------------------------
# The house credit on what Save writes
#
# Evan, 2026-09-22: every picture that leaves FrostByte carries "Chart by
# Evan J. Lane · FROSTBYTE", and where a page has no header or strip to hold
# it, the capture grows one -- a black band with a cyan lid under the grab,
# the credit in the strip's cyan ("make the text cyan blue"). The sky draws
# its own data bar and the globe has it in its title card, so those two are
# marked "credited" and get no second one.
# ---------------------------------------------------------------------------
def test_the_panels_copy_of_the_credit_matches_the_products():
    import fb_banner
    assert G.SpaceViewPanel._CREDIT == fb_banner.LITE_BRAND


def test_the_pages_that_credit_themselves_say_so():
    pages = G.SpaceViewPanel.PAGES
    assert pages["sky"].get("credited"), "the sky draws its own data bar"
    assert pages["globe"].get("credited"), "the globe's title card carries it"
    assert not pages["swx"].get("credited"), \
        "the dashboard has neither, so its capture grows a strip"


def test_the_grown_strip_is_a_band_under_the_picture():
    """Under the grab, never over it: the page keeps every pixel it had and
    the canvas is one strip taller, with the lid in the house accent."""
    from PyQt6.QtGui import QColor, QPixmap
    pix = QPixmap(900, 400)
    pix.fill(QColor("#101820"))
    out = G.SpaceViewPanel._with_credit_strip(pix, "SPACE WEATHER DASHBOARD")
    assert out.width() == 900
    bh = out.height() - 400
    assert 18 <= bh <= 40, bh
    # The picture is untouched, the band under it is black...
    assert QColor(out.pixel(10, 10)).name() == "#101820"
    assert QColor(out.pixel(10, out.height() - 4)).name() == "#000000"
    # ...under a cyan lid, and there is type in the band.
    assert QColor(out.pixel(10, 400)).name() == "#00bfff"
    ink = sum(QColor(out.pixel(x, 400 + bh // 2)).name() != "#000000"
              for x in range(900))
    assert ink > 50, "nothing was written in the strip"


def test_a_page_that_credits_itself_is_captured_as_it_stands(win, tmp_path,
                                                             monkeypatch):
    """The sky's own data bar already says it, so Save must not stack a
    second credit under the picture -- and the dashboard, which has none,
    must get one."""
    from PyQt6.QtGui import QColor, QImage, QPixmap
    panel = G.SpaceViewPanel(win)
    try:
        pix = QPixmap(600, 300)
        pix.fill(QColor("#101820"))
        monkeypatch.setattr(panel, "_grab_whole", lambda: pix)
        panel._built["sky"] = {"path": str(tmp_path / "live_sky.html"),
                               "at": 0.0}
        panel._built["swx"] = {"path": str(tmp_path / "space_wx.html"),
                               "at": 0.0}

        panel._kind = "sky"
        shot = panel._shot_beside(str(tmp_path / "live_sky.html"))
        assert QImage(shot).height() == 300, "the sky was given a second strip"

        panel._kind = "swx"
        shot = panel._shot_beside(str(tmp_path / "space_wx.html"))
        assert QImage(shot).height() > 300, "the dashboard got no credit"
    finally:
        panel.deleteLater()


# ---------------------------------------------------------------------------
# The Astronomy block: the earth's pin and the Where box say the same thing
# ---------------------------------------------------------------------------
# Evan, 2026-09-23: "you can click a point on the globe under sky (web) and
# it'll jump to that position, while nothing in the sidebar changes. then,
# its almost (if not completely) impossible to get back to the original
# ICAO without restarting the app. clicking generate does something else
# which starts up a python job".
def _sky_on_screen(win, tmp_path, loc="KVPC"):
    """The sky built for `loc` and loaded, with setUrl recorded rather than
    navigating a real view to a stub file."""
    _goto(win)
    panel = win._sky_panel
    win.astro_date.setText("")
    win.astro_time.setText("")
    win.astro_loc.setText(loc)
    page = tmp_path / "live_sky.html"
    page.write_text("<html>sky</html>")
    calls = []
    # an INSTANCE attribute over the class's method, taken off again with
    # del -- never by storing the bound method: a view holding its own
    # bound method is a reference cycle that is only broken at interpreter
    # exit, after QApplication, and the process segfaults leaving
    panel._view.setUrl = lambda u: calls.append(u.toLocalFile())
    panel.aim(force=True)
    rec = panel._built["sky"]
    rec["path"] = str(page)
    panel._load(str(page), "sky", (34.12, -84.85,
                                   "KVPC (Cartersville Airport)"))
    del calls[:]
    return panel, calls


def test_a_pin_moved_on_the_earth_lands_in_the_where_box(win, tmp_path,
                                                         no_real_builds):
    panel, calls = _sky_on_screen(win, tmp_path)
    try:
        n = len(no_real_builds)
        panel._got_obs({"lat": 47.6213, "lon": -121.0588, "home": False})
        assert win.astro_loc.text() == "47.62/-121.06"
        assert "47.62°N 121.06°W" in panel.windowTitle(), panel.windowTitle()
        assert "moved on the earth" in panel.status.text()
        # arriving at the tab, or finishing an edit elsewhere in the block,
        # must not throw away the sky the reader is looking at
        panel.aim()
        panel.aim()
        assert len(no_real_builds) == n and not calls, (no_real_builds[n:],
                                                        calls)
    finally:
        del panel._view.setUrl


def test_the_way_home_gives_the_box_its_words_back(win, tmp_path,
                                                   no_real_builds):
    panel, calls = _sky_on_screen(win, tmp_path)
    try:
        panel._got_obs({"lat": 47.62, "lon": -121.06, "home": False})
        # the page's ↩ KVPC
        panel._got_obs({"lat": 34.12, "lon": -84.85, "home": True})
        assert win.astro_loc.text() == "KVPC", win.astro_loc.text()
        assert "KVPC" in panel.windowTitle(), panel.windowTitle()
        assert panel._moved_to is None
    finally:
        del panel._view.setUrl


def test_typing_the_station_back_reloads_rather_than_rebuilds(
        win, tmp_path, no_real_builds):
    """The other road home: type KVPC into Where. The page for KVPC is the
    one on screen, so it is reloaded -- it opens on its own spot -- at no
    cost of a build."""
    panel, calls = _sky_on_screen(win, tmp_path)
    try:
        panel._got_obs({"lat": 47.62, "lon": -121.06, "home": False})
        n = len(no_real_builds)
        win.astro_loc.setText("KVPC")
        panel.aim()
        assert len(no_real_builds) == n, no_real_builds[n:]
        assert calls, "the moved page was left on screen"
        assert panel._moved_to is None
    finally:
        del panel._view.setUrl


def test_generate_builds_the_sky_at_the_moved_pin(win, tmp_path,
                                                  no_real_builds):
    """Generate is the explicit ask: the box names the pin, so the page is
    built THERE -- with that spot's own terrain horizon, which a moved pin
    on the old page cannot have."""
    panel, calls = _sky_on_screen(win, tmp_path)
    try:
        panel._got_obs({"lat": 47.62, "lon": -121.06, "home": False})
        n = len(no_real_builds)
        win.on_run_space_sky()
        QApplication.processEvents()
        assert len(no_real_builds) == n + 1, no_real_builds[n:]
        kind, loc, where = no_real_builds[-1]
        assert kind == "sky" and loc == "47.62/-121.06", no_real_builds[-1]
        assert where and abs(where[0] - 47.62) < 0.01, where
    finally:
        del panel._view.setUrl


def test_each_astronomy_generate_makes_what_it_is_named_for(win):
    """The block's Generate shows the SKY; the poster and the Sun Map are
    blocks of their own, each with its own Generate. The Qt Live Sky window
    and the Sky (web) button are gone from the rail."""
    rows = {label: fn for _row, label, fn, _g in win._run_rows[TAB]}
    assert rows.get("Astronomy") == win.on_run_space_sky, rows
    assert rows.get("Sky Poster") == win.on_run_astro, rows
    assert rows.get("Sun Map") == win.on_run_sun_map, rows
    assert "Astro" not in rows
    from PyQt6.QtWidgets import QPushButton
    block = win._specialty_named_rows["astro"]
    texts = [b.text() for b in block.findChildren(QPushButton)]
    assert not any("Live Sky" in t or "Sky (web)" in t or "Sun Map" in t
                   for t in texts), texts


def test_the_sun_map_reads_the_boxes_as_local_time(win):
    """One set of boxes, one meaning: 20:00 on 23 Sep at KVPC is EDT, so the
    Sun Map is drawn for 00:00Z on the 24th -- the same instant the sky and
    the poster use."""
    win.astro_loc.setText("KVPC")
    assert win._sun_map_utc("20260923", "20:00") == ("20260924", "00:00")
    assert win._sun_map_utc("", "") == ("", "")


def test_the_page_tells_the_panel_by_a_console_line(win, tmp_path,
                                                    no_real_builds):
    """The page SAYS a move ("FB_OBS {...}" on its console) and the app's
    page class hands it to the panel -- pushed, so nothing is left pending
    when the app closes, which a polled runJavaScript was."""
    panel, calls = _sky_on_screen(win, tmp_path)
    try:
        page = panel._view.page()
        assert "FB_OBS" in getattr(page, "fb_messages", {}), \
            "the panel never asked its page for pin moves"
        page.javaScriptConsoleMessage(
            0, 'FB_OBS {"lat": 64.13, "lon": -21.9, "home": false}', 1,
            "live_sky.html")
        assert win.astro_loc.text() == "64.13/-21.90", win.astro_loc.text()
        page.javaScriptConsoleMessage(
            0, 'FB_OBS {"lat": 34.12, "lon": -84.85, "home": true}', 1,
            "live_sky.html")
        assert win.astro_loc.text() == "KVPC", win.astro_loc.text()
    finally:
        del panel._view.setUrl
