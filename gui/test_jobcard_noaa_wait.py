"""A job held up by NOAA's download limit says so on its card's status line, then
hands the line back. fb_nomads prints the "Waiting on NOAA" line; JobCard reads it."""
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
import time

from PyQt6.QtWidgets import QApplication
import fb_nomads
import frostbyte_gui

app = QApplication.instance() or QApplication(["frostbyte-tests"])


def _pump(seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def test_wait_line_takes_the_status_and_gives_it_back():
    card = frostbyte_gui.JobCard("GEFS ensemble")
    card.set_status("Fetching members")
    card.append_log(f"{fb_nomads.WAIT_PREFIX}1 s \u2014 other FrostByte jobs are downloading "
                    f"from NOAA too.\n")
    assert card.status_label.text().startswith("Waiting on NOAA's download limit")
    assert "about 1 s" in card.status_label.text()
    assert "Waiting on NOAA: about 1 s" in card.log.toPlainText()   # the reason stays in the log
    _pump(1.8)
    assert card.status_label.text() == "Fetching members"


def test_a_newer_status_is_not_clobbered_by_the_restore():
    card = frostbyte_gui.JobCard("HRRR")
    card.set_status("Fetching")
    card.append_log(f"{fb_nomads.WAIT_PREFIX}1 s \u2014 x.\n")
    card.set_status("Rendered F003 (3/18)")
    _pump(1.8)
    assert card.status_label.text() == "Rendered F003 (3/18)"


def test_ordinary_lines_leave_the_status_alone():
    card = frostbyte_gui.JobCard("NAM")
    card.set_status("Fetching")
    card.append_log("Downloading https://nomads.ncep.noaa.gov/... Waiting on NOAA's reply\n")
    assert card.status_label.text() == "Fetching"
