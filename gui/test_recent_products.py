"""Recents have to reflect what the user actually RAN.

THE BUG THIS PINS. `_push_recent` was only ever called from the command
palette, so the "Recent:" chip strip and the palette's empty state told a
regular who works straight off the tabs nothing about their own habits — they
showed the curated starter set forever, however many maps had been generated.
Every product handler is now wrapped (before the tabs are built, so the
Generate buttons bind the wrapper) and files its product on a successful run.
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

from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtWidgets import QApplication, QPushButton

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None

# Handlers that deliberately have no Recents entry: they are not products in
# the search index, so a recent naming one could never be looked up again.
UNTRACKED = {
    "on_run_mets",              # METAR decoder shortcut, not an index entry
    "on_run_tc_discussion",     # text discussion, launched from a storm card
    "on_generate_state_md",     # state mesoscale discussions, index has none
}


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _settle(1500)
        # Never let a test write the user's settings.json, and never let one
        # test's recents leak into the next.
        _win._update_config = lambda **kv: None
    _win._recent_products = []
    _win._recent_pending = None
    return _win


def _titles(win):
    return {e["title"] for e in win._product_index}


def _quiet_errors(monkeypatch):
    """Swallow the modal error dialog — but through QMessageBox, so
    `_error`'s own bookkeeping still runs."""
    monkeypatch.setattr(frostbyte_gui.QMessageBox, "critical",
                        staticmethod(lambda *a, **k: None))


def _no_jobs(win, monkeypatch):
    """Nothing in this file may actually launch a render."""
    launched = []
    monkeypatch.setattr(win, "_spawn_job",
                        lambda cmd, *a, **k: launched.append(list(cmd)))
    return launched


# --- the table itself ---------------------------------------------------

def test_every_tracked_title_is_a_real_product():
    """A recent that isn't in the index is a chip that can't be drawn."""
    win = window()
    known = _titles(win)
    bad = [t for t in win._RECENT_PRODUCT_TITLES.values()
           if isinstance(t, str) and t not in known]
    assert not bad, f"tracked titles missing from the product index: {bad}"


def test_every_product_handler_is_tracked():
    """New product, new handler — this fails until it files a recent too."""
    handlers = {n for n in dir(frostbyte_gui.WeatherLauncherApp)
                if n.startswith(("on_run_", "on_generate_"))}
    missed = handlers - set(frostbyte_gui.WeatherLauncherApp
                            ._RECENT_PRODUCT_TITLES) - UNTRACKED
    assert not missed, f"handlers that file no recent: {sorted(missed)}"


# --- running a product from its own tab ---------------------------------

def test_a_run_from_the_tab_files_a_recent(monkeypatch):
    win = window()
    _no_jobs(win, monkeypatch)
    win.metar_icao.setText("KFFC")

    win.on_run_metar()

    assert win._recent_products[:1] == ["Airport Weather (METAR)"]


def test_a_handler_still_ignores_the_clicked_flag(monkeypatch):
    """THE ARITY TRAP, checked where it fails cleanly. The wrapper takes
    *args, and Qt reads that as "this slot wants the signal's arguments" — so
    a plain Run button starts handing its `clicked(bool)` to a handler that
    takes none, and the button raises TypeError instead of running anything.
    Calling the handler with no arguments never sees it."""
    win = window()
    _no_jobs(win, monkeypatch)
    win.metar_icao.setText("KFFC")

    win.on_run_metar(False)                     # exactly what clicked() sends

    assert win._recent_products[:1] == ["Airport Weather (METAR)"]


def test_a_real_button_click_files_a_recent(monkeypatch):
    """And the binding order: a button wired during setup_utilities_tab() has
    to be holding the wrapper, not the bare method."""
    win = window()
    launched = _no_jobs(win, monkeypatch)
    win.metar_icao.setText("KFFC")
    btn = win.metar_icao.parentWidget().findChildren(QPushButton)[0]

    btn.click()

    assert launched, "the Run button never reached the handler"
    assert win._recent_products[:1] == ["Airport Weather (METAR)"]


def test_the_region_picker_names_the_product(monkeypatch):
    """One handler serves the whole CONUS analysis row, so the recent has to
    come from the picker rather than from the handler's name."""
    win = window()
    _no_jobs(win, monkeypatch)
    win.conus_map_type.setCurrentText("Surface Analysis (MSLP)")

    win.on_run_conus()

    assert win._recent_products[:1] == ["Surface Analysis (MSLP)"]


def test_the_day_button_names_its_own_day(monkeypatch):
    """SPC Day 1/2/3 are three index entries behind one handler."""
    win = window()
    _no_jobs(win, monkeypatch)

    win.on_generate_state_spc("ga", 2)

    assert win._recent_products[:1] == ["State Severe Outlook (SPC Day 2)"]


def test_newest_first_without_duplicates(monkeypatch):
    win = window()
    _no_jobs(win, monkeypatch)
    win.metar_icao.setText("KFFC")
    win.taf_icao.setText("KFFC")

    win.on_run_metar()
    win.on_run_taf()
    win.on_run_metar()

    assert win._recent_products == ["Airport Weather (METAR)",
                                    "Airport Forecast (TAF)"]


def test_a_run_that_bails_files_nothing(monkeypatch):
    """An empty ICAO gets the error dialog, not a slot in Recents."""
    win = window()
    _no_jobs(win, monkeypatch)
    _quiet_errors(monkeypatch)
    win.metar_icao.setText("")

    win.on_run_metar()

    assert win._recent_products == []


def test_an_unknown_title_is_dropped():
    """Region rows carry products the CONUS-based index doesn't list."""
    win = window()

    win._push_recent("Dust / Shamal Potential (not in the index)")

    assert win._recent_products == []


# --- what the user actually sees ----------------------------------------

def test_the_chip_strip_follows_a_run(monkeypatch):
    win = window()
    _no_jobs(win, monkeypatch)
    win.taf_icao.setText("KFFC")

    win.on_run_taf()

    chips = [win._chip_bar.itemAt(i).widget()
             for i in range(win._chip_bar.count())]
    labels = [c.text() for c in chips if isinstance(c, QPushButton)]
    assert labels[:1] == ["Airport Forecast (TAF)"]


def test_the_palette_empty_state_follows_a_run(monkeypatch):
    win = window()
    _no_jobs(win, monkeypatch)
    win.taf_icao.setText("KFFC")
    win.on_run_taf()

    palette = frostbyte_gui.CommandPalette(win, win._product_index,
                                           win._reveal_entry)
    palette._refilter("")
    rows = [palette.results.item(i).data(frostbyte_gui.Qt.ItemDataRole.UserRole)
            for i in range(palette.results.count())]
    titles = [r["title"] for r in rows if isinstance(r, dict)]
    assert titles[:1] == ["Airport Forecast (TAF)"]
