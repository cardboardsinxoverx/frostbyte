"""Upgrading from 0.4.0 keeps the map panels' hover-preview choice.

In 0.4.0 the Satellite and Radar map panels' bottom row was "Generate
immediately on pick" then "Preview sector on hover". Generate-on-pick has left
the panels, and hover took its slot. Panel checkboxes are keyed by layout path
(they are the panel's attributes, not the window's), so a 0.4.0 settings.json
put the Generate choice on hover and dropped the real one.

The first tests need no window; the last builds WeatherLauncherApp (about
5 GB) and must run alone, under a memory cap.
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

from PyQt6.QtCore import QEventLoop, QTimer                     # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

SATRAD = "Satellite & Radar"
_SAT = "QTabWidget@0/QStackedWidget@sib:0/QWidget@tab:Satellite/SatSectorMapPanel@1"
_RAD = "QTabWidget@0/QStackedWidget@sib:0/QWidget@tab:Radar/RadarMapPanel@1"
_NOW = {f"{_SAT}/QCheckBox@6.0", f"{_RAD}/QCheckBox@6.0", "@sat_bird"}


def _migrate(entries, keys):
    return frostbyte_gui.WeatherLauncherApp._ui_state_migrate_map_toggles(
        entries, keys)


def test_a_040_snapshot_moves_hover_into_its_new_slot_and_drops_generate():
    old = {"@sat_bird": ["combo", "GOES-East (GOES-19)"],
           f"{_SAT}/QCheckBox@6.0": ["check", False],     # Generate: off
           f"{_SAT}/QCheckBox@6.1": ["check", True],      # hover: on
           f"{_RAD}/QCheckBox@6.0": ["check", True],      # Generate: on
           f"{_RAD}/QCheckBox@6.1": ["check", False]}     # hover: off
    got = _migrate(old, _NOW)
    assert got == {"@sat_bird": ["combo", "GOES-East (GOES-19)"],
                   f"{_SAT}/QCheckBox@6.0": ["check", True],
                   f"{_RAD}/QCheckBox@6.0": ["check", False]}
    assert list(got) == ["@sat_bird", f"{_SAT}/QCheckBox@6.0",
                         f"{_RAD}/QCheckBox@6.0"]      # order kept
    assert f"{_SAT}/QCheckBox@6.1" in old              # the file is not edited


def test_a_snapshot_this_layout_wrote_is_left_alone():
    """The hover choice a reader made after upgrading is theirs."""
    now = {"@sat_bird": ["combo", "GOES-East (GOES-19)"],
           f"{_SAT}/QCheckBox@6.0": ["check", False],
           f"{_RAD}/QCheckBox@6.0": ["check", True]}
    assert _migrate(now, _NOW) is now


def test_a_layout_that_has_a_second_checkbox_again_is_not_migrated():
    keys = _NOW | {f"{_SAT}/QCheckBox@6.1"}
    snap = {f"{_SAT}/QCheckBox@6.0": ["check", False],
            f"{_SAT}/QCheckBox@6.1": ["check", True]}
    assert _migrate(snap, keys) is snap


def _settle(ms=250):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def test_the_window_restores_a_040_hover_choice_onto_both_panels():
    win = frostbyte_gui.WeatherLauncherApp()
    _settle(1500)
    sat, rad = win.sat_map_panel, win.radar_map_panel
    tab = win._capture_ui_state()[SATRAD]
    sat_key = next(k for k in tab
                   if "SatSectorMapPanel@" in k and k.endswith("/QCheckBox@6.0"))
    rad_key = next(k for k in tab
                   if "RadarMapPanel@" in k and k.endswith("/QCheckBox@6.0"))
    was = (sat.hover_chk.isChecked(), rad.hover_chk.isChecked())
    # One named key so the snapshot is replayed by key, at its current value.
    bird = {"@sat_bird": tab["@sat_bird"]}
    old = dict(bird)
    old[sat_key] = ["check", False]                   # Generate: off
    old[sat_key[:-1] + "1"] = ["check", True]          # hover: on
    old[rad_key] = ["check", True]                    # Generate: on
    old[rad_key[:-1] + "1"] = ["check", False]         # hover: off
    try:
        sat.hover_chk.setChecked(False)
        rad.hover_chk.setChecked(True)
        win._apply_ui_state({SATRAD: old})
        assert sat.hover_chk.isChecked() is True, "0.4.0's Generate landed on hover"
        assert rad.hover_chk.isChecked() is False, "0.4.0's Generate landed on hover"
        # ...and the next save writes that choice under hover's own key.
        saved = win._capture_ui_state()[SATRAD]
        assert saved[sat_key] == ["check", True]
        assert saved[rad_key] == ["check", False]
        assert sat_key[:-1] + "1" not in saved

        # A file this layout wrote keeps its hover choice as it stands.
        now = dict(bird)
        now[sat_key], now[rad_key] = ["check", False], ["check", True]
        win._apply_ui_state({SATRAD: now})
        assert sat.hover_chk.isChecked() is False
        assert rad.hover_chk.isChecked() is True
    finally:
        sat.hover_chk.setChecked(was[0])
        rad.hover_chk.setChecked(was[1])
