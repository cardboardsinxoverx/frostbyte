"""Closing the launcher ends FrostByte, and nothing it started outlives it.

WHY. On 2026-09-21 Evan closed an installed 0.5.4 and it kept running for two
hours with no window, its rotas building storm trackers, globe refreshes and
forecast frames until a SIGTERM ended it. The same evening his dev app did it
again in front of us: the window closed, and the process sat behind a
"Something went wrong" box until he dismissed it.

Two things were wrong, and this file pins both.

* The app trusted Qt's quit-on-last-window rule. On Qt 6.11 that rule never
  fires while any window without a parent is up (the crash handler's box is
  one), and the quit it arranges is a POSTED event that Qt throws away if any
  window is shown before it is delivered. Nothing asks again. The subprocess
  tests below show Qt alone staying up in both cases, and
  fb_watchdog.end_with ending the app anyway.

* Closing stopped only the lanes closeEvent knew by name. A radar pane's dual
  and quad lanes belong to the pane, so Qt's teardown killed them later, with
  their finished() still connected, into widgets it had already destroyed.
  That RuntimeError is what raised the box (and _ana_done's is the one in the
  log of the SIGTERM that ended the 0.5.4).

The subprocess tests start helpers with `python -c` rather than forking
pytest (see never-fork-pytest): they need their own QApplication and their
own event loop, and a real exit().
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
import subprocess
import sys
import time

import pytest
from PyQt6 import sip
from PyQt6.QtCore import QEventLoop, QProcess, QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import fb_limits                                                # noqa: E402
import fb_watchdog                                              # noqa: E402
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

REPO = _fb_sources.ROOT

# A launcher, the way the app's __main__ wires one, in a process of its own.
# argv: scenario, "1" to register fb_watchdog.end_with, "0" for Qt alone.
_SCRIPT = r"""
import os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, sys.argv[3])
scenario, wired = sys.argv[1], sys.argv[2] == "1"
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtWidgets import QApplication, QMainWindow, QWidget, QLabel, QVBoxLayout
import fb_watchdog

app = QApplication(["exit-test"])
said = []

class Launcher(QMainWindow):
    refuse = 1 if scenario == "refused" else 0

    def closeEvent(self, ev):
        said.append("launcher closed")
        if self.refuse:
            self.refuse -= 1
            said.append("refused")
            ev.ignore()
            return
        if scenario == "window_after_close":
            # a pane popping back, a tooltip, a message box: anything shown in
            # the turn after the close
            QTimer.singleShot(0, pane.show)
        super().closeEvent(ev)

class Pane(QLabel):
    # A popped-out radar pane: its close is refused, and it goes home.
    def closeEvent(self, ev):
        said.append("pane refused")
        ev.ignore()
        self.setWindowFlags(Qt.WindowType.Widget)
        home.addWidget(self)

win = Launcher()
body = QWidget()
home = QVBoxLayout(body)
win.setCentralWidget(body)
pane = Pane("radar")
if scenario == "window_after_close":
    pane.setParent(win, Qt.WindowType.Window)       # made, not shown yet
else:
    home.addWidget(pane)
win.show()
app.processEvents()
if scenario == "stray":
    stray = QWidget()                 # a window of its own: no parent
    stray.show()
if scenario == "sigterm":
    pane.setParent(win, Qt.WindowType.Window)       # popped out
    pane.show()
if wired:
    fb_watchdog.end_with(win, app)

def report():
    print("RUNNING", said, flush=True)
    os._exit(3)

if scenario == "sigterm":
    QTimer.singleShot(200, lambda: fb_watchdog._ask_qt_to_quit(app))
else:
    QTimer.singleShot(200, win.close)
if scenario == "refused":
    QTimer.singleShot(1200, lambda: print("STILL UP", win.isVisible(), flush=True))
    QTimer.singleShot(1300, win.close)
QTimer.singleShot(3000, report)
rc = app.exec()
print("EXITED", rc, said, flush=True)
os._exit(0)
"""


def _launch(scenario, wired):
    out = subprocess.run(
        [sys.executable, "-c", _SCRIPT, scenario, "1" if wired else "0", REPO],
        capture_output=True, text=True, timeout=60, cwd=REPO,
        env=dict(os.environ, QT_QPA_PLATFORM="offscreen"))
    lines = [ln for ln in out.stdout.splitlines()
             if ln.startswith(("EXITED", "RUNNING", "STILL UP"))]
    assert lines, f"no verdict from the helper:\n{out.stdout}\n{out.stderr}"
    return lines


# --- Qt alone: the two ways its rule leaves a closed launcher running -------
def test_qt_alone_stays_up_behind_a_window_with_no_parent():
    """The control for the test below it, and the first reason end_with
    exists: one parentless window up (the crash box was one) and closing the
    launcher leaves the process running."""
    assert _launch("stray", wired=False)[-1].startswith("RUNNING")


def test_qt_alone_forgets_its_quit_when_a_window_shows_after_the_close():
    """The second reason. Qt's quit is posted, and showing ANY window before
    it is delivered removes it -- here a popped-out pane shown in the turn
    after the close. Qt does not ask again."""
    assert _launch("window_after_close", wired=False)[-1].startswith("RUNNING")


# --- fb_watchdog.end_with: the launcher's close decides -------------------
def test_closing_the_launcher_ends_the_app_past_a_window_with_no_parent():
    assert _launch("stray", wired=True)[-1].startswith("EXITED 0")


def test_closing_the_launcher_ends_the_app_when_a_window_shows_after():
    assert _launch("window_after_close", wired=True)[-1].startswith("EXITED 0")


def test_a_refused_close_leaves_the_app_up_until_a_close_goes_through():
    """closeEvent may still say no (a folder move asks first). That close must
    not end the app; the next one, accepted, must."""
    lines = _launch("refused", wired=True)
    assert lines[0] == "STILL UP True"
    assert lines[-1].startswith("EXITED 0")
    assert "refused" in lines[-1]


def test_a_sigterm_closes_the_launcher_first():
    """Qt's quit() closes windows in no set order and gives up at the first
    that refuses, and a popped-out radar pane refuses every close. So the
    signal handler closes the LAUNCHER, whose closeEvent is the one that
    saves the session, and end_with takes it from there."""
    last = _launch("sigterm", wired=True)[-1]
    assert last.startswith("EXITED 0")
    assert "launcher closed" in last


# --- nothing started under the launcher outlives its close ----------------
def _pump(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def _sleeper(owner, heard):
    """A lane the way a rota starts one, doing nothing for a minute."""
    proc = QProcess(owner)
    proc.finished.connect(lambda *a: heard.append(a))
    fb_limits.start_lane(proc, sys.executable,
                         ["-c", "import time; time.sleep(60)"])
    assert proc.waitForStarted(10_000)
    return proc


def _gone(pid):
    try:
        import psutil
    except ImportError:
        return True                       # QProcess says so; nothing more
    return not psutil.pid_exists(pid) or \
        psutil.Process(pid).status() == psutil.STATUS_ZOMBIE


def test_stop_lanes_stops_timers_and_kills_lanes_without_a_word():
    """_stop_lanes on a plain owner: the heartbeat stops, the lane dies, and
    its finished() is never delivered -- that delivery, into a torn-down
    window, was the RuntimeError."""
    owner = QWidget()
    beat = QTimer(owner)
    beat.start(50)
    heard = []
    proc = _sleeper(owner, heard)
    pid = proc.processId()
    assert frostbyte_gui._stop_lanes(owner) == 1
    _pump(200)
    assert not beat.isActive()
    assert proc.state() == QProcess.ProcessState.NotRunning
    assert heard == []
    assert _gone(pid)
    owner.deleteLater()


def test_a_radar_pane_lane_ending_after_its_widgets_is_quiet():
    """Tonight's traceback: _NexradLinkedPane._finished -> finish ->
    set_placeholder on a ZoomPanImage Qt had already destroyed."""
    img = frostbyte_gui.ZoomPanImage()
    pane = frostbyte_gui._NexradLinkedPane(None, img)
    pane.code = "N0G"
    sip.delete(img)
    pane._finished(9, QProcess.ExitStatus.CrashExit)       # must not raise
    assert pane.proc is None


class _GoneProc:
    """A stand-in process whose C++ half is already gone."""


def test_ana_done_survives_its_clock_going_first(monkeypatch):
    """The traceback in the log of the SIGTERM that ended the closed 0.5.4:
    _ana_done -> clock.stop() on a QTimer the teardown had deleted."""
    win = _window()
    clock = QTimer(win)
    sip.delete(clock)
    proc = _GoneProc()
    monkeypatch.setattr(win, "_ana_clock", clock, raising=False)
    monkeypatch.setattr(win, "_ana_proc", proc, raising=False)
    monkeypatch.setattr(win, "_ana_aimed_off", proc, raising=False)
    monkeypatch.setattr(win, "_ana_tick", lambda *a, **k: None)
    monkeypatch.setattr(win, "model_browser", None)     # no page to refresh
    win._ana_done({"key": "ana:test", "label": "test chart"}, 9, proc)
    assert win._ana_proc is None


# --- the crash handler on the way out --------------------------------------
@pytest.fixture
def hook(monkeypatch):
    """The app's excepthook, with the box recorded instead of shown and the
    journal left alone (it is the user's own file)."""
    shown = []
    monkeypatch.setattr(sys, "excepthook", sys.excepthook)   # restored after
    monkeypatch.setattr(frostbyte_gui, "fb_errlog", None)
    monkeypatch.setattr(QMessageBox, "critical", staticmethod(
        lambda parent, title, text, *a, **k: shown.append((parent, title))))
    monkeypatch.setattr(fb_watchdog, "_CLOSING", __import__("threading").Event())
    frostbyte_gui.install_qt_excepthook()
    return shown


def test_the_crash_box_stays_down_once_frostbyte_is_closing(hook):
    """A modal box on the way out runs an event loop of its own, and that loop
    is then the only thing keeping the process alive -- with every timer in it
    still firing. Printed and journaled, never shown, once closing."""
    err = RuntimeError("wrapped C/C++ object has been deleted")
    sys.excepthook(RuntimeError, err, None)
    assert [t for _p, t in hook] == ["Something went wrong"]
    fb_watchdog.mark_closing()
    sys.excepthook(RuntimeError, err, None)
    assert len(hook) == 1


def test_a_lane_finishing_into_the_closed_window_is_filed_as_teardown(
        hook, monkeypatch):
    """Closing deletes the window's children; a lane QProcess's destructor
    emits finished into a window that is half gone. Journaled as a WARNING
    once closing -- the same error before the close is still a CRASH."""
    import fb_errlog
    filed = []

    class _Journal:
        is_teardown_race = staticmethod(fb_errlog.is_teardown_race)

        @staticmethod
        def note_exception(exc_type, exc, tb, where="", level="CRASH"):
            filed.append((where, level))

    monkeypatch.setattr(frostbyte_gui, "fb_errlog", _Journal)
    err = RuntimeError("wrapped C/C++ object of type WeatherLauncherApp "
                       "has been deleted")
    monkeypatch.setattr(fb_watchdog, "closing", lambda: False)
    sys.excepthook(RuntimeError, err, None)
    monkeypatch.setattr(fb_watchdog, "closing", lambda: True)
    sys.excepthook(RuntimeError, err, None)
    sys.excepthook(ValueError, ValueError("x"), None)
    assert filed == [("slot", "CRASH"), ("teardown", "WARNING"),
                     ("slot", "CRASH")]


def test_the_crash_box_sits_over_the_launcher(hook, monkeypatch):
    """Not a window of its own: a parentless box is exactly the kind of window
    Qt will not quit behind."""
    owner = QWidget()
    owner.show()
    monkeypatch.setattr(fb_watchdog, "main_window", lambda: owner)
    sys.excepthook(ValueError, ValueError("x"), None)
    assert hook[-1][0] is owner
    owner.hide()
    owner.deleteLater()


# --- the real launcher ------------------------------------------------------
_win = None


def _window():
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _pump(1500)
        _win._update_config = lambda **kv: None      # never touch settings.json
    return _win


def test_closing_the_launcher_stops_every_rota_and_lane():
    """LAST in this file: it closes the shared launcher.

    The heartbeat is the tropical rota's own -- the one that went on building
    storm trackers behind the closed 0.5.4 -- and the lane belongs to the
    radar PANEL, not the window, the way the dual and quad lanes do. Neither
    is on closeEvent's list of names."""
    win = _window()
    win._trop_auto_fetch_storms = lambda: None       # no feeds, no builds
    win._trop_auto_start()
    assert win._trop_auto_timer.isActive()
    heard = []
    proc = _sleeper(win.nexrad_viewer, heard)
    pid = proc.processId()
    win.close()
    _pump(300)
    assert not win._trop_auto_timer.isActive()
    running = [t for t in win.findChildren(QTimer) if t.isActive()]
    assert running == [], f"{len(running)} timers still ticking under the closed launcher"
    assert proc.state() == QProcess.ProcessState.NotRunning
    assert heard == []
    assert _gone(pid)
