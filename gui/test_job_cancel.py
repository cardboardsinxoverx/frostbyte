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
from PyQt6.QtWidgets import QApplication
import frostbyte_gui

# The argv list must not be empty. QApplication([]) leaves QtWebEngine with no
# program name ("Argument list is empty, the program name is not passed to
# QCoreApplication") and the first QWebEngineView built afterwards SIGABRTs the
# interpreter -- which, since this app is created at import, takes down whatever
# else the suite is running. Cost of a name: nothing.
app = QApplication.instance() or QApplication(["frostbyte-tests"])


def test_job_card_cancellation_safety():
    card = frostbyte_gui.JobCard("Test Discussion", closable=True)
    assert not card.cancelled

    # Simulate cancellation via close action
    card.cancelled = True
    card.done = True

    # Ensure calling methods on a cancelled card does not crash or raise exceptions
    card.append_log("Some log line")
    card.clear_log()
    card.set_status("In Progress")
    card.set_progress(0.5)
    card.set_busy(True)
    card.set_eta("1 min")
    card.mark_done(False)
    card._set_border("#FF0000")
    card._toggle()

    assert card.cancelled
    assert card.done


def test_is_card_valid():
    class DummyApp(frostbyte_gui.WeatherLauncherApp):
        def __init__(self):
            pass

    dummy = DummyApp()
    card = frostbyte_gui.JobCard("Test Job")
    assert dummy._is_card_valid(card)

    card.cancelled = True
    assert not dummy._is_card_valid(card)


class _Proc:
    """Just enough of a Popen for kill_tree."""
    pid = 424242

    def __init__(self):
        self.calls = []

    def poll(self):
        return None

    def terminate(self):
        self.calls.append("terminate")

    def kill(self):
        self.calls.append("kill")


def _runner_without_init():
    r = frostbyte_gui.ScriptRunner.__new__(frostbyte_gui.ScriptRunner)
    r.process = _Proc()
    r.cancelled = False
    return r


def test_a_hard_cancel_on_windows_never_names_sigkill(monkeypatch):
    """Windows has no signal.SIGKILL. The ✕ on a running job used to schedule
    kill_tree(signal.SIGKILL) 2.5 s later, which raised AttributeError there
    (an error box after every cancel) and cut closeEvent's teardown short."""
    import types
    fake_signal = types.SimpleNamespace(SIGTERM=15, SIGINT=2)      # no SIGKILL
    monkeypatch.setattr(frostbyte_gui, "signal", fake_signal)
    monkeypatch.setattr(frostbyte_gui.os, "name", "nt")
    r = _runner_without_init()
    r.kill_tree()
    r.kill_tree(hard=True)
    assert r.process.calls == ["terminate", "kill"]
    assert r.cancelled


def test_no_caller_passes_a_posix_only_signal_to_kill_tree():
    import inspect
    src = inspect.getsource(frostbyte_gui)
    assert "kill_tree(signal." not in src
