"""The launcher's shell: its keys.

WHAT THIS PINS.

1. Ctrl+K. The search bar, the F1 sheet and the User Guide all say "press
   Ctrl+K from anywhere", and for a whole release it did nothing: the key was
   bound once by hand and again off _shortcut_table, and Qt treats two
   same-context shortcuts as ambiguous and fires neither. So no sequence may
   be bound twice, and Ctrl+K has to actually open the palette.
"""
import os

from PyQt6.QtCore import QEventLoop, Qt, QTimer
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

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


def test_the_shortcut_sheet_still_lists_ctrl_k():
    win = window()
    rows = [r for _g, items in win._shortcut_table() for r in items]
    assert [r[0] for r in rows].count("Ctrl+K") == 1
    bound = [sc for sc in win._shortcuts
             if sc.key() == QKeySequence("Ctrl+K")]
    assert len(bound) == 1
