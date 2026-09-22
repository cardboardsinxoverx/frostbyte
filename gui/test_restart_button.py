"""The Restart button, from the click to the queued command.

WHY THIS IS TESTED AT THE GUI LEVEL TOO. test_relaunch.py pins what command a
restart runs; this pins the half that can strand a user. The button must not
spawn anything itself (the app holds a locked on-disk web profile, so the new
instance cannot start until this one is gone), it must go out through the
ordinary closeEvent (which is where the session is saved), and a close that is
REFUSED must un-queue the restart — otherwise a cancelled restart lies in wait
and relaunches the app the next time it is quit for real.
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
from PyQt6.QtWidgets import QApplication, QMessageBox

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _settle(1500)
        _win._update_config = lambda **kv: None      # never touch settings.json
    frostbyte_gui._queue_restart(None)
    return _win


def _answer(monkeypatch, accept):
    """Drive the confirm box without a human: the accept button is the one
    added with AcceptRole, which is what _restart_app compares against."""
    def _exec(self):
        self._fb_pick = None
        for b in self.buttons():
            if self.buttonRole(b) == QMessageBox.ButtonRole.AcceptRole:
                self._fb_pick = b
        return 0
    monkeypatch.setattr(QMessageBox, "exec", _exec)
    monkeypatch.setattr(QMessageBox, "clickedButton",
                        lambda self: getattr(self, "_fb_pick", None) if accept
                        else None)


def test_the_button_is_on_the_settings_tab():
    """It lives in the About/updates card, beside the check that sends people
    off to install the build this button then loads."""
    win = window()
    assert win.restart_btn is not None
    assert win.restart_btn.isEnabled()
    assert "Restart" in win.restart_btn.text()
    # The card says what pressing it will actually run.
    assert win.restart_status.text().startswith("Starts:")


def test_the_shortcut_is_bound_and_listed():
    """Ctrl+Shift+R comes off the same table the shortcut sheet is built from,
    so the binding and the documentation cannot drift apart."""
    win = window()
    rows = [r for _g, items in win._shortcut_table() for r in items]
    hit = [r for r in rows if r[0] == "Ctrl+Shift+R"]
    assert len(hit) == 1
    assert hit[0][2] == win._restart_app
    assert any(sc.key().toString() == "Ctrl+Shift+R" for sc in win._shortcuts)


def test_restart_queues_a_command_and_closes(monkeypatch):
    """The click writes the command down and closes the window; the spawn is
    the bottom of __main__'s job, once Qt is down."""
    win = window()
    _answer(monkeypatch, accept=True)
    closed = []
    monkeypatch.setattr(type(win), "close",
                        lambda self: (closed.append(True), True)[1])
    monkeypatch.setattr(frostbyte_gui.QApplication, "instance",
                        staticmethod(lambda: None))     # don't quit the tests
    win._restart_app()
    assert closed == [True]
    # What got queued is what fb_relaunch says to run — the button does not
    # get to build a command of its own.
    assert frostbyte_gui._PENDING_RESTART == frostbyte_gui.fb_relaunch.command()
    assert any(a.endswith(("frostbyte_gui.py", "frostbyte", "launch.bat"))
               for a in frostbyte_gui._PENDING_RESTART)


def test_the_button_spawns_nothing_itself(monkeypatch):
    """Two FrostBytes on one persistent QWebEngineProfile is a fight over
    Chromium's lock on it, so nothing may start while this process is up."""
    win = window()
    _answer(monkeypatch, accept=True)
    monkeypatch.setattr(type(win), "close", lambda self: True)
    monkeypatch.setattr(frostbyte_gui.QApplication, "instance",
                        staticmethod(lambda: None))

    def _boom(*a, **k):
        raise AssertionError("the button launched FrostByte itself")
    monkeypatch.setattr(frostbyte_gui.fb_relaunch, "spawn", _boom)
    win._restart_app()


def test_cancelling_the_dialog_queues_nothing(monkeypatch):
    win = window()
    _answer(monkeypatch, accept=False)
    monkeypatch.setattr(type(win), "close",
                        lambda self: (_ for _ in ()).throw(
                            AssertionError("cancel closed the window")))
    win._restart_app()
    assert frostbyte_gui._PENDING_RESTART is None


def test_a_refused_close_un_queues_the_restart(monkeypatch):
    """closeEvent can still veto — it asks before abandoning a folder move. A
    restart left queued after that would fire the next time the user quit."""
    win = window()
    _answer(monkeypatch, accept=True)
    monkeypatch.setattr(type(win), "close", lambda self: False)
    win._restart_app()
    assert frostbyte_gui._PENDING_RESTART is None


def test_nothing_queued_means_nothing_launched(monkeypatch):
    """The exit path runs on every quit, not just a restart."""
    frostbyte_gui._queue_restart(None)
    monkeypatch.setattr(frostbyte_gui.fb_relaunch, "spawn",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("launched on an ordinary quit")))
    assert frostbyte_gui._run_queued_restart() is False


def test_a_failed_launch_is_reported_not_raised(monkeypatch, capsys):
    """There is no window left to put a dialog in, and raising here would take
    the exit path down as well. Say where to find the app, on stderr."""
    frostbyte_gui._queue_restart(["/nope/frostbyte"])
    monkeypatch.setattr(frostbyte_gui.fb_relaunch, "spawn",
                        lambda *a, **k: (_ for _ in ()).throw(OSError("nope")))
    assert frostbyte_gui._run_queued_restart() is False
    assert "/nope/frostbyte" in capsys.readouterr().err
    frostbyte_gui._queue_restart(None)


def test_running_jobs_are_counted_for_the_warning():
    """The dialog's "N jobs still running" line comes from the same liveness
    test _kill_all_jobs uses, so it cannot describe a different set."""
    win = window()

    class _Live:
        process = type("P", (), {"poll": staticmethod(lambda: None)})()

    class _Done:
        process = type("P", (), {"poll": staticmethod(lambda: 0)})()

    win._runners.add(_Live())
    win._runners.add(_Done())
    try:
        assert win._live_job_count() == 1
    finally:
        win._runners.clear()
