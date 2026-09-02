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
