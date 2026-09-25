"""_UiPolish's combo half: every QComboBox in the process gets the styled
delegate its open list needs, a tick after it is polished rather than inside
the Polish event (swapping the delegate mid-polish was a SIGSEGV).

No launcher is built here -- only the app-wide filter, on bare combos."""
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

from PyQt6.QtCore import QCoreApplication, QEvent                 # noqa: E402
from PyQt6.QtTest import QTest                                     # noqa: E402
from PyQt6.QtWidgets import (QApplication, QComboBox,               # noqa: E402
                             QFileDialog, QStyledItemDelegate)

import frostbyte_gui                                               # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])
frostbyte_gui._UiPolish.install(app)


def _spin(ms=150):
    """Let the deferred ticks run. A dialog polishes its children over
    several passes, so a fixed handful of processEvents() is not enough."""
    QTest.qWait(ms)


def test_a_combo_built_anywhere_gets_the_styled_delegate():
    """A combo no FrostByte helper built (sector_map, fb_mapwin, a NEXRAD
    tool) is styled by the filter -- after the polish, not during it."""
    cb = QComboBox()
    cb.addItems(["a", "b"])
    cb.ensurePolished()
    assert not cb.property("fbPopupStyled"), \
        "the delegate was swapped inside the Polish event"
    _spin(0)
    assert cb.property("fbPopupStyled")
    assert type(cb.itemDelegate()) is QStyledItemDelegate
    cb.deleteLater()
    _spin()


def test_a_combo_that_dies_before_the_tick_takes_its_timer_with_it():
    """The deferred styling rides a timer parented to the combo, so a combo
    deleted in the same pass as its polish is never touched afterwards."""
    cb = QComboBox()
    cb.ensurePolished()
    cb.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _spin()                                   # would crash on a dangling combo


def test_combos_qt_builds_itself_are_styled_and_survive_teardown():
    """A non-native file dialog's combos are created in C++, where sip is
    not told when they die: exactly the case a closure guarded by
    sip.isdeleted cannot cover."""
    dlg = QFileDialog()
    dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dlg.show()
    _spin()
    combos = dlg.findChildren(QComboBox)
    assert combos and all(c.property("fbPopupStyled") for c in combos)
    dlg.close()
    dlg.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _spin()


def test_a_second_dialog_torn_down_before_the_tick_is_safe():
    dlg = QFileDialog()
    dlg.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dlg.show()                                  # polishes its C++ combos
    dlg.close()
    dlg.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _spin()
