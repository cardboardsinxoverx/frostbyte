"""The launcher's shell: its keys, and whether it fits on the screen.

WHAT THIS PINS.

1. Ctrl+K. The search bar, the F1 sheet and the User Guide all say "press
   Ctrl+K from anywhere", and for a whole release it did nothing: the key was
   bound once by hand and again off _shortcut_table, and Qt treats two
   same-context shortcuts as ambiguous and fires neither. So no sequence may
   be bound twice, and Ctrl+K has to actually open the palette.

2. The minimum width. Five Recent chips in a plain row made the ribbon, and so
   the window, at least ~1800 px wide -- off the right edge of a 1366, 1440,
   1536 (1920 at 125%) or 1600 px screen. The chips now live in a FitRow,
   which shows what fits and hides the rest, and the window has to fit a
   1366 px screen.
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

from PyQt6.QtCore import QEventLoop, QSize, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton, QWidget

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    """The main window, built once -- it is the expensive part."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _settle(1500)
        _win._update_config = lambda **kv: None      # never touch settings.json
    return _win


# --- keys -------------------------------------------------------------------
def test_no_key_sequence_is_bound_twice_on_the_window():
    win = window()
    seqs = [sc.key().toString()
            for sc in win.findChildren(QShortcut)
            if sc.parent() is win and sc.isEnabled()]
    assert seqs, "no shortcuts found on the window"
    dupes = sorted({s for s in seqs if seqs.count(s) > 1})
    assert not dupes, f"bound more than once (Qt fires neither): {dupes}"
    assert seqs.count("Ctrl+K") == 1


def test_ctrl_k_opens_the_product_search(monkeypatch):
    win = window()
    opened, ambiguous = [], []
    monkeypatch.setattr(frostbyte_gui.CommandPalette, "exec",
                        lambda self: opened.append(self) or 0)
    for sc in win.findChildren(QShortcut):
        sc.activatedAmbiguously.connect(lambda: ambiguous.append(1))
    win.show()
    win.activateWindow()
    _settle(300)
    try:
        QTest.keyClick(win, Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier)
        _settle(100)
        assert not ambiguous, "Ctrl+K was reported ambiguous -- bound twice"
        assert opened, "Ctrl+K did not open the product search"
        assert opened[-1] is win._palette
    finally:
        win.hide()


# --- width ------------------------------------------------------------------
def test_the_window_fits_a_1366_px_screen():
    win = window()
    win.resize(1920, 1000)
    _settle(200)
    assert win._chip_bar.count() >= 5, "the Recent row has no chips to test with"
    got = win.minimumSizeHint().width()
    assert got <= 1366, f"the launcher needs {got} px of width"


def test_the_recent_chips_step_out_rather_than_widen_the_window():
    win = window()
    win.show()
    try:
        win.resize(1920, 1000)
        _settle(300)
        bar = win._chip_bar
        chips = [bar.itemAt(i).widget() for i in range(bar.count())]
        assert all(c.isVisible() for c in chips), "a wide window hid chips"
        win.resize(1250, 900)
        _settle(300)
        shown = [c.isVisible() for c in chips]
        assert not all(shown), "nothing gave way on a narrow window"
        # A prefix: the most recent chips are the ones kept.
        assert shown == sorted(shown, reverse=True), shown
        assert win.width() <= 1250 + 1
    finally:
        win.hide()


def test_the_default_geometry_lands_inside_a_1366_px_work_area(monkeypatch):
    """Centered for a width the layout then overrides, the window's right
    edge lands past the screen."""
    from types import SimpleNamespace
    from PyQt6.QtCore import QRect
    win = window()
    area = QRect(0, 0, 1366, 728)
    monkeypatch.setattr(win, "screen",
                        lambda: SimpleNamespace(availableGeometry=lambda: area))
    win.show()
    try:
        _settle(200)
        win._apply_default_geometry()
        _settle(200)
        assert win.width() >= win.minimumSizeHint().width()
        assert win.x() >= area.left()
        assert win.x() + win.width() <= area.right() + 1, \
            f"right edge at {win.x() + win.width()} on a {area.width()} px screen"
    finally:
        win.hide()


# --- FitRow on its own ------------------------------------------------------
def _row(widths, spacing=8):
    host = QWidget()
    row = frostbyte_gui.FitRow(host, spacing=spacing)
    chips = []
    for w in widths:
        b = QPushButton("x")
        b.setFixedSize(QSize(w, 24))
        row.addWidget(b)
        chips.append(b)
    return host, row, chips


def test_fitrow_asks_for_no_width_and_shows_what_fits():
    host, row, chips = _row([100, 100, 100, 100])
    assert host.minimumSizeHint().width() == 0
    assert row.sizeHint().width() == 4 * 100 + 3 * 8
    host.resize(250, 30)
    host.show()
    try:
        _settle(100)
        assert [c.isVisible() for c in chips] == [True, True, False, False]
        assert chips[1].geometry().right() < 250
        host.resize(500, 30)
        _settle(100)
        assert all(c.isVisible() for c in chips)
        host.resize(90, 30)
        _settle(100)
        assert not any(c.isVisible() for c in chips)
    finally:
        host.hide()


def test_fitrow_keeps_order_instead_of_backfilling_a_short_chip():
    host, _row_, chips = _row([100, 300, 40])
    host.resize(200, 30)
    host.show()
    try:
        _settle(100)
        assert [c.isVisible() for c in chips] == [True, False, False]
    finally:
        host.hide()


def test_fitrow_settles_instead_of_relaying_itself_forever():
    """The FlowLayout wedge of 2026-09-09 was a layout whose own pass
    scheduled the next one. Hiding a chip invalidates the row; the pass that
    follows must change nothing and schedule nothing."""
    host, row, chips = _row([100, 100, 100, 100])
    passes = []
    real = frostbyte_gui.FitRow.setGeometry

    def counting(self, rect):
        passes.append(rect.width())
        return real(self, rect)

    frostbyte_gui.FitRow.setGeometry = counting
    host.show()
    try:
        host.resize(250, 30)
        _settle(200)
        passes.clear()
        _settle(300)
        assert passes == [], f"the row keeps laying itself out: {passes[:10]}"
        assert [c.isVisible() for c in chips] == [True, True, False, False]
    finally:
        frostbyte_gui.FitRow.setGeometry = real
        host.hide()


def test_fitrow_forgets_a_chip_it_gave_back():
    """_refresh_chips empties the row with takeAt and adds new chips; a chip
    taken out must not leave a stale visibility behind for the next one."""
    host, row, chips = _row([100, 100])
    host.resize(90, 30)
    host.show()
    try:
        _settle(100)
        while row.count():
            row.takeAt(0).widget().deleteLater()
        assert row._shown == {}
        b = QPushButton("new")
        b.setFixedSize(QSize(50, 24))
        row.addWidget(b)
        _settle(100)
        assert b.isVisible()
    finally:
        host.hide()


# --- the retired result deck ---------------------------------------------------
def test_the_retired_result_deck_is_not_built():
    """Every launch used to build a second product bar and preview stack into
    a hidden, unparented widget nobody could see, and every deck_* attribute
    on it looked live. Products have one home: the product window docked on
    the Preview tab."""
    win = window()
    for name in ("_preview_host", "preview_area", "preview_label",
                 "preview_text", "preview_stack", "deck_save_btn",
                 "deck_explain_btn", "deck_web_btn", "deck_counter",
                 "_results", "_result_idx"):
        assert not hasattr(win, name), f"{name} is still built"
    assert win._preview_view is win._view_host()


def test_a_rows_find_and_save_come_back_to_its_own_product(tmp_path, monkeypatch):
    """The CONUS row's 📁 Find and 💾 Save searched the retired deck, which
    nothing fed, so after any mesoanalysis run they said "No mesoanalysis map
    generated yet". They now come back to that run's product in the product
    window, even with other products landed on top of it."""
    scratch, out = tmp_path / "scratch", tmp_path / "out"
    monkeypatch.setattr(frostbyte_gui, "PREVIEW_ROOT", str(scratch))
    monkeypatch.setattr(frostbyte_gui.fb_paths, "OUTPUT_DIR", str(out))
    day = scratch / "weather_maps" / "20260917"
    day.mkdir(parents=True)
    meso, other = day / "meso_sector_mw.png", day / "surface_conus.png"
    for p in (meso, other):
        p.write_bytes(b"\x89PNG not really")
    flashes = []
    win = window()
    monkeypatch.setattr(win, "_flash_status",
                        lambda msg, *a, **k: flashes.append(msg))
    try:
        win._route_preview_batch([str(meso)], "weather_maps · meso", "conus_meso")
        win._route_preview_batch([str(other)], "weather_maps · sfc")
        assert win.header_products_btn.isEnabled()
        pw = win._product_win
        assert pw._current().path == str(other)

        win.on_conus_find_result()
        assert pw._current().path == str(meso), flashes

        win._route_preview_batch([str(other)], "weather_maps · sfc")
        win.on_conus_save_result()
        kept = out / "weather_maps" / "20260917" / "meso_sector_mw.png"
        assert kept.exists(), flashes
        assert pw._current().path == str(kept)
        win.on_conus_save_result()                    # already kept: said so
        assert "already" in flashes[-1]
    finally:
        if win._product_win is not None:
            win._product_win.clear_all()
        getattr(win, "_tagged_slides", {}).clear()


def test_the_shortcut_sheet_still_lists_ctrl_k():
    win = window()
    rows = [r for _g, items in win._shortcut_table() for r in items]
    assert [r[0] for r in rows].count("Ctrl+K") == 1
    bound = [sc for sc in win._shortcuts
             if sc.key() == QKeySequence("Ctrl+K")]
    assert len(bound) == 1
