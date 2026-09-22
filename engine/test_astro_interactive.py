"""Astro's in-process interactive hook: the poster as a live figure, not a PNG.

THE BUGS THESE PIN.

1. Astro's Interactive switch used to append `--interactive`, which had the
   SUBPROCESS stand up its own Tk window. Run that same argv in-process (which
   is what the hook does) and a second toolkit's mainloop starts inside the Qt
   app, off the UI thread, and hangs it. Under capture the run must hand its
   hover panels over on the figure and never reach `show_figure_scrollable`.

2. fb_figcapture hands figures back in CLOSE order, and astro flushes the
   standalone dome to disk before the poster it was cut from — so the viewer
   opened on the dome. Pages carry their own running order and get sorted back.

3. The panels are the whole point of the mode: a poster you can only look at is
   the PNG. The hover bodies the run builds have to survive the handover.

4. The capture flag is process-global. A render that raises must not leave it
   set, or the next CLI run in the same process silently stops writing files.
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

import matplotlib                                             # noqa: E402
matplotlib.use("Agg")

import pytest                                                 # noqa: E402

import astro                                                  # noqa: E402
import fb_figcapture                                          # noqa: E402
from interactive_viewer import Page                           # noqa: E402


# ---------------------------------------------------------------------------
# The handover, on a real render
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def rendered(tmp_path_factory):
    """One real KATL render, shared — it costs the better part of ten seconds.

    The scratch is redirected into the test's own tmp dir so the "nothing is
    written" claim below is checked against a folder nothing else can touch.
    """
    import logging

    scratch = tmp_path_factory.mktemp("astro_scratch")
    calls, said = [], []
    orig_default, orig_show = fb_figcapture._default_scratch, astro.show_figure_scrollable
    fb_figcapture._default_scratch = lambda: str(scratch)
    astro.show_figure_scrollable = lambda *a, **kw: calls.append(a) or True

    class _Heard(logging.Handler):
        def emit(self, record):
            said.append(record.getMessage())

    heard = _Heard()
    logging.getLogger().addHandler(heard)
    try:
        pages = astro.render_interactive(["KATL"])
    finally:
        logging.getLogger().removeHandler(heard)
        fb_figcapture._default_scratch = orig_default
        astro.show_figure_scrollable = orig_show
    return pages, scratch, calls, said


def test_the_run_hands_back_its_figures(rendered):
    pages, _, _, _ = rendered
    assert [p.title for p in pages] == ["Sky & Solar System", "Sky Dome"]


def test_the_poster_leads_not_whichever_closed_first(rendered):
    """Bug 2: the dome is saved and closed BEFORE the poster, so capture order
    is the reverse of reading order."""
    pages, _, _, _ = rendered
    assert pages[0].title == "Sky & Solar System"
    assert pages[0].fig.get_size_inches()[1] > pages[1].fig.get_size_inches()[1]


def test_the_hover_bodies_survive_the_handover(rendered):
    """Bug 3: the sky panel comes across with its bodies and its cursor readout."""
    pages, _, _, _ = rendered
    sky = pages[0].panels[0]
    assert sky["ax"] is not None
    assert callable(sky["cursor"])
    # The Sun, the Moon, the planets, the geo-sats, the named stars and the
    # deep-sky objects — a handful would mean the build fell over part way.
    assert len(sky["bodies"]) > 100
    titles = {b["title"] for b in sky["bodies"]}
    assert {"Sun", "Moon", "Mars", "Jupiter"} <= titles
    for body in sky["bodies"]:
        assert body["lines"] and body["color"]


def test_no_second_toolkit_is_stood_up(rendered):
    """Bug 1: the Qt viewer owns the window; Tk must never be reached."""
    _, _, calls, _ = rendered
    assert calls == []


def test_nothing_is_written(rendered):
    """Interactive is a look, not a keep — the poster's savefig is suppressed."""
    _, scratch, _, _ = rendered
    assert not list(scratch.rglob("*.png"))


def test_the_flag_is_left_off(rendered):
    assert astro._INTERACTIVE_CAPTURE is False


def test_the_run_does_not_claim_a_file_it_never_wrote(rendered):
    """Both save sites log "Generated <path>" right after a savefig the capture
    suppressed — the poster's and, missed the first time, the dome's."""
    _, _, _, said = rendered
    assert not [m for m in said if "Generated" in m], said


# ---------------------------------------------------------------------------
# The wrapper's own bookkeeping, without paying for a render
# ---------------------------------------------------------------------------
def _fake_pages(monkeypatch, figs):
    monkeypatch.setattr(fb_figcapture, "run",
                        lambda main_fn, argv: [Page(f, title="Figure") for f in figs])


def test_labels_and_order_come_off_the_figures(monkeypatch):
    from matplotlib.figure import Figure
    dome, poster = Figure(), Figure()
    dome._fb_page_title, dome._fb_page_order = "Sky Dome", 1
    poster._fb_page_title, poster._fb_page_order = "Sky & Solar System", 0
    poster._fb_hover_panels = [{"ax": None, "bodies": [], "cursor": None}]
    _fake_pages(monkeypatch, [dome, poster])          # capture (close) order

    pages = astro.render_interactive([])

    assert [p.title for p in pages] == ["Sky & Solar System", "Sky Dome"]
    assert len(pages[0].panels) == 1


def test_an_unlabeled_figure_keeps_its_place_at_the_end(monkeypatch):
    """A figure the run left open without labeling is still a page, not a crash."""
    from matplotlib.figure import Figure
    stray, poster = Figure(), Figure()
    poster._fb_page_title, poster._fb_page_order = "Sky & Solar System", 0
    _fake_pages(monkeypatch, [stray, poster])

    pages = astro.render_interactive([])

    assert [p.title for p in pages] == ["Sky & Solar System", "Figure"]


def test_a_render_that_blows_up_does_not_leave_the_flag_set(monkeypatch):
    """Bug 4: the flag suppresses file writes, so a leak silently breaks the CLI."""
    def _boom(main_fn, argv):
        raise RuntimeError("horizons is down")
    monkeypatch.setattr(fb_figcapture, "run", _boom)

    with pytest.raises(RuntimeError):
        astro.render_interactive([])
    assert astro._INTERACTIVE_CAPTURE is False


def test_the_hook_forces_interactive_on_whatever_argv_says(monkeypatch):
    """The GUI stopped passing --interactive; an in-process render IS the
    interactive view, so the flag has to carry that on its own."""
    seen = {}

    def _spy(location, time_str=None, date_str=None, **kw):
        seen.update(kw, location=location)

    monkeypatch.setattr(astro, "generate_astro_plot", _spy)
    astro._INTERACTIVE_CAPTURE = True
    try:
        astro.main(["KATL"])
    finally:
        astro._INTERACTIVE_CAPTURE = False

    assert seen["location"] == "KATL"
    assert seen["interactive"] is True


# ---------------------------------------------------------------------------
# The GUI side: which route the switch on the Astro row now takes
# ---------------------------------------------------------------------------
from PyQt6.QtCore import QTimer, QEventLoop                    # noqa: E402
from PyQt6.QtWidgets import QApplication                       # noqa: E402

import frostbyte_gui                                           # noqa: E402

_app = QApplication.instance() or QApplication(["frostbyte-tests"])
_win = None


def _window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        loop = QEventLoop()
        QTimer.singleShot(1500, loop.quit)
        loop.exec()
    return _win


def _astro_run(monkeypatch, switch_on):
    win = _window()
    seen = {}
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, out=None, want_anim=False, interactive=None:
                        seen.update(cmd=cmd, interactive=interactive))
    win.astro_loc.setText("KATL")
    win.astro_date.setText("")
    win.astro_time.setText("")
    win.astro_light.setChecked(False)
    win.astro_interactive.setChecked(switch_on)
    win.on_run_astro()
    return seen


def test_the_switch_no_longer_shells_out_to_tk(monkeypatch):
    """It used to append --interactive, which is what opened the Tk window."""
    seen = _astro_run(monkeypatch, switch_on=True)
    assert "--interactive" not in seen["cmd"]
    assert seen["interactive"] is True


def test_off_leaves_the_global_preference_in_charge(monkeypatch):
    """None, not False: a user who turned the shared Interactive mode on still
    gets it here, exactly as on every other product's row."""
    seen = _astro_run(monkeypatch, switch_on=False)
    assert seen["interactive"] is None
    assert "--interactive" not in seen["cmd"]


# ---------------------------------------------------------------------------
# The standalone CLI still gets its own window
# ---------------------------------------------------------------------------
def test_the_command_line_still_opens_the_tk_window(tmp_path, monkeypatch):
    """The Tk path is the OTHER half of the branch the capture flag added. If it
    silently stops being taken, `astro.py LOC --interactive` from a terminal
    becomes a plain render with no window and nothing says so."""
    shown = []
    monkeypatch.setattr(astro, "show_figure_scrollable",
                        lambda fig, attach=None, **kw: shown.append(attach) or True)
    monkeypatch.setattr(astro.fb_paths, "OUTPUT_DIR", str(tmp_path))

    assert astro._INTERACTIVE_CAPTURE is False       # i.e. a command-line run
    astro.main(["KATL", "nopolar", "--interactive"])

    assert len(shown) == 1
    # It hands over an attach callback, not a finished panel list: the hover has
    # to bind to the canvas Tk builds, which does not exist yet at this point.
    assert callable(shown[0])
    # And the command line still writes its files.
    assert list(tmp_path.rglob("astro_KATL_*.png"))
