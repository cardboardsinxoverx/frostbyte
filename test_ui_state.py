"""Picker-state persistence: a saved snapshot has to land back on the widget it
came from.

THE BUG THIS PINS. Snapshots used to be one flat list per tab, replayed by
index. Qt does not hand the children back in a fixed order: a QTabWidget raises
its current page, which moves that page to the end of its parent's children
list, so on Satellite & Radar the capture order flipped with whichever sub-tab
was open. Written on the Satellite sub-tab and replayed on the Radar one, every
radar value landed on a satellite picker.
"""
import os

from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import frostbyte_gui                                            # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_win = None
SATRAD = "Satellite & Radar"


def _settle(ms=250):
    """Let Qt do the work it deferred to the event loop."""
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def window():
    """The main window, built once and shared — it costs seconds to build."""
    global _win
    if _win is None:
        _win = frostbyte_gui.WeatherLauncherApp()
        _settle(1500)      # the sub-tabs and their cards finish wiring up here
    return _win


def _on_subtab(win, idx):
    win.satrad_subtabs.setCurrentIndex(idx)
    _settle(50)


def test_snapshot_is_independent_of_the_open_sub_tab():
    """The whole point: park on either sub-tab, get the same snapshot."""
    win = window()
    win = window()

    _on_subtab(win, 0)                                  # Satellite
    on_sat = win._capture_ui_state()
    _on_subtab(win, 1)                                  # Radar
    on_radar = win._capture_ui_state()
    _on_subtab(win, 0)
    back_on_sat = win._capture_ui_state()

    assert on_sat == on_radar
    assert on_sat == back_on_sat
    # Not vacuously equal: the tab really does hold both sub-pages' pickers.
    keys = on_sat[SATRAD]
    assert any("tab:Satellite" in k for k in keys)
    assert any("tab:Radar" in k for k in keys)


def test_every_tab_keys_the_same_slots_across_a_sub_tab_switch():
    """Same slots, same keys — for every tab, not just the nested one. The
    traversal ORDER is free to change; only the key decides where a value
    lands."""
    win = window()
    win = window()

    def keyed(tab):
        slots = win._ui_state_slots(tab)
        by_key = {k: win._ui_state_kind(w) for w, k in slots}
        assert len(by_key) == len(slots), tab           # keys are unique
        return by_key

    for tab in win._UI_STATE_TABS:
        _on_subtab(win, 0)
        before = keyed(tab)
        _on_subtab(win, 1)
        assert before == keyed(tab), tab
        assert before, tab                              # every tab has pickers


def test_a_named_picker_keeps_its_key_across_a_sub_tab_switch():
    """The per-widget form of the above, on pickers we can name: these four are
    what the mixed-up snapshot was pushing onto each other."""
    win = window()
    win = window()
    page = win._tab_pages[SATRAD]
    named = (win.sat_bird, win.glm_switch, win.radar_product, win.radar_wwa)

    _on_subtab(win, 0)
    before = [win._ui_state_path(w, page) for w in named]
    _on_subtab(win, 1)
    after = [win._ui_state_path(w, page) for w in named]

    assert None not in before
    assert before == after
    assert "tab:Satellite" in before[0] and "tab:Radar" in before[2]


def test_values_round_trip_onto_their_own_widgets():
    """Set the pickers on both sub-pages, save from one sub-tab, restore from
    the other, and every value comes back where it started. The floater field
    is the one the real settings.json came back empty."""
    win = window()
    win = window()

    _on_subtab(win, 0)
    win.glm_switch.setChecked(True)
    win.sat_storm.setEditText("12W")
    win.radar_wwa.setChecked(True)
    radar_product = win.radar_product.itemText(win.radar_product.count() - 1)
    win.radar_product.setCurrentText(radar_product)
    _settle(50)

    saved = win._capture_ui_state()                     # saved from Satellite

    # Scramble everything the snapshot is supposed to put back.
    win.glm_switch.setChecked(False)
    win.sat_storm.setEditText("")
    win.radar_wwa.setChecked(False)
    win.radar_product.setCurrentIndex(0)
    _settle(50)

    _on_subtab(win, 1)                                  # ...restored on Radar
    win._apply_ui_state(saved)
    _settle(50)

    assert win.glm_switch.isChecked()
    assert win.sat_storm.currentText() == "12W"
    assert win.radar_wwa.isChecked()
    assert win.radar_product.currentText() == radar_product


def _positional(win, tab):
    """The pre-key format: one flat [kind, value] list per tab, by position."""
    return [list(ent) for ent in
            (win._capture_ui_state()[tab][k] for _, k in win._ui_state_slots(tab))]


def test_old_positional_snapshot_is_dropped_for_a_tab_with_sub_tabs():
    """We cannot know which sub-tab an old list was written on, so it is not
    replayed at all — better one launch on defaults than radar's settings
    pushed onto the satellite pickers."""
    win = window()
    win = window()

    _on_subtab(win, 0)
    stale = _positional(win, SATRAD)
    # Same kinds, same length — the old guards would have accepted this — but
    # every value is wrong.
    for ent in stale:
        if ent[0] == "check":
            ent[1] = not ent[1]
        elif ent[0] == "line":
            ent[1] = "wrong"
        else:
            ent[1] = "wrong"

    before = win._capture_ui_state()[SATRAD]
    win._apply_ui_state({SATRAD: stale})
    _settle(50)
    assert win._capture_ui_state()[SATRAD] == before


def test_old_positional_snapshot_still_restores_a_flat_tab():
    """Tabs without sub-tabs were never mis-ordered, so an upgrading user keeps
    their settings there instead of losing them to the format change."""
    win = window()
    win = window()
    tab = "State Maps"

    slots = win._ui_state_slots(tab)
    widgets = [w for w, _ in slots]
    for w in widgets:
        if isinstance(w, QCheckBox):
            w.setChecked(not w.isChecked())
        elif isinstance(w, QLineEdit):
            w.setText("KDMH")
    _settle(50)
    stale = _positional(win, tab)
    wanted = win._capture_ui_state()[tab]

    for w in widgets:                                   # scramble it back
        if isinstance(w, QCheckBox):
            w.setChecked(not w.isChecked())
        elif isinstance(w, QLineEdit):
            w.setText("KIAD")
    _settle(50)
    assert win._capture_ui_state()[tab] != wanted

    win._apply_ui_state({tab: stale})
    _settle(50)
    assert win._capture_ui_state()[tab] == wanted


def test_a_moved_widget_costs_only_its_own_entry():
    """Keys, not positions: a snapshot from a different layout restores what it
    still recognizes and silently skips the rest."""
    win = window()
    win = window()
    tab = "Regional Maps"

    saved = win._capture_ui_state()
    combos = [w for w, _ in win._ui_state_slots(tab)
              if isinstance(w, QComboBox) and w.count() > 1]
    assert combos                                       # the tab has pickers
    target = combos[-1]
    wanted = target.currentText()

    entries = dict(saved[tab])
    entries["QWidget@9/QComboBox@3"] = ["combo", "a widget that is not there"]
    entries.pop(next(k for w, k in win._ui_state_slots(tab) if w is not target),
                None)
    target.setCurrentIndex((target.currentIndex() + 1) % max(target.count(), 1))
    _settle(50)

    win._apply_ui_state({tab: entries})
    _settle(50)
    assert target.currentText() == wanted


# --------------------------------------------------------------------------
# saved pickers must survive a layout change
# --------------------------------------------------------------------------
def test_keys_are_attribute_names_not_positions():
    """THE BUG. State was keyed by a widget's position in the layout tree
    ("QWidget@1/QFrame@0/QComboBox@1"), so moving a combo into a rail — or
    stacking a grid from two columns into one — renamed every key on the tab
    and silently reset a whole session's pickers. An attribute name is the
    same wherever the widget is sitting."""
    win = window()
    slots = win._ui_state_slots("Regional Maps")
    named = [k for _w, k in slots if k.startswith("@")]
    assert len(named) >= len(slots) - 3, (
        f"only {len(named)}/{len(slots)} keys are stable names")
    assert "@conus_sector" in named


def test_the_key_does_not_depend_on_where_the_widget_sits():
    """The property that matters. Checked without actually moving anything —
    an earlier draft reparented conus_sector into a throwaway holder to prove
    the point and never put it back, which quietly dropped it out of the tab
    and cost every test after this one a slot."""
    win = window()
    names = win._ui_state_attr_names()
    w = win.conus_sector
    assert names.get(id(w)) == "conus_sector"
    key = dict(win._ui_state_slots("Regional Maps"))[w]
    assert key == "@conus_sector"
    # The key is built from that name alone — no layout position in it.
    assert "@" in key and "/" not in key


def test_an_old_path_keyed_snapshot_is_migrated():
    """Everything already on disk is path-keyed. Those paths describe a
    layout that no longer exists, but the ORDER they were written in still
    matches the order the widgets come back in."""
    win = window()
    slots = win._ui_state_slots("Regional Maps")
    old = {}
    for i, (w, _key) in enumerate(slots):
        old[f"QWidget@{i}/QComboBox@0"] = [win._ui_state_kind(w), ""]
    got = win._ui_state_migrate_paths("Regional Maps", old, slots)
    # Migrated onto the CURRENT keys, one for one.
    assert set(got) == {k for _w, k in slots}


def test_a_changed_sub_tab_does_not_poison_the_others():
    """Specialty Plots is where this bit: another session had added a control
    to the Aviation rows, so a whole-tab positional replay declined and took
    the seven innocent sub-tabs down with it. Each sub-tab is judged alone."""
    win = window()
    tab = "Specialty Plots"
    page = win._tab_pages[tab]
    slots = win._ui_state_slots(tab)
    old, dropped = {}, False
    for i, (w, _key) in enumerate(slots):
        sub = win._ui_state_subtab_of(win._ui_state_path(w, page) or "")
        if sub == "Aviation" and not dropped:
            dropped = True               # Aviation is one short: it declines
            continue
        old[f"QWidget@tab:{sub}/QComboBox@{i}"] = [win._ui_state_kind(w), ""]
    got = win._ui_state_migrate_paths(tab, old, slots)
    assert got, "every sub-tab declined"
    kept = {win._ui_state_subtab_of(win._ui_state_path(w, page) or "")
            for w, k in slots if k in got}
    assert "Aviation" not in kept, "Aviation changed shape and must decline"
    assert len(kept) >= 5, f"only {kept} survived"


def test_a_kind_mismatch_still_declines():
    """The guard that stops a replay landing every value one slot off."""
    win = window()
    slots = win._ui_state_slots("Regional Maps")
    old = {f"QWidget@{i}/X@0": ["check", True] for i in range(len(slots))}
    got = win._ui_state_migrate_paths("Regional Maps", old, slots)
    assert got == {} or len(got) < len(slots)


def test_capture_and_apply_round_trips():
    """Whatever the keys are, a snapshot has to replay onto itself."""
    win = window()
    win.conus_sector.setCurrentText("SE")
    snap = win._capture_ui_state()
    win.conus_sector.setCurrentText("CONUS")
    win._apply_ui_state(snap)
    assert win.conus_sector.currentText() == "SE"


# --------------------------------------------------------------------------
# the forecast model, and the switches that keep their own settings
# --------------------------------------------------------------------------
def test_the_forecast_model_is_saved_and_restored():
    """The model row's buttons are a view of a hidden combo, and that combo
    had no parent: the snapshot walks the tab page's children, so the model
    was never written at close nor restored at launch. A 0.4.0 settings file's
    '@fcst_model' was dropped, presets lost it, and every relaunch came back
    on GFS."""
    win = window()
    win.fan_prebuild_enabled = False          # no rota builds from this test
    tab = "Regional Maps"
    page = win._tab_pages[tab]
    assert page.isAncestorOf(win.fcst_model), "the model combo is nobody's child"
    assert not win.fcst_model.isVisible()
    win.fcst_region.setCurrentText("CONUS")
    win.fcst_model.setCurrentText("HRRR")
    _settle(50)
    snap = win._capture_ui_state()
    assert snap[tab].get("@fcst_model") == ["combo", "HRRR"]
    win.fcst_model.setCurrentText("GFS")
    _settle(50)
    win._apply_ui_state(snap)                 # a relaunch, or a ★ preset
    _settle(50)
    assert win.fcst_model.currentText() == "HRRR"
    # what a 0.4.0 settings.json wrote comes back too
    win.fcst_model.setCurrentText("GFS")
    win._apply_ui_state({tab: {"@fcst_region": ["combo", "CONUS"],
                               "@fcst_model": ["combo", "NAM"]}})
    assert win.fcst_model.currentText() == "NAM"
    win.fcst_model.setCurrentText("GFS")


def test_a_control_with_its_own_setting_is_left_out_of_the_snapshot(
        monkeypatch):
    """🔁 Pre-build writes fan_prebuild_enabled when flipped, and the
    snapshot is written only at a clean close. After a crash the stale
    snapshot switched a user's OFF back ON, and loading a preset did the same
    and started the rota. The Interactive switches and the Saved-look combos
    are the same two-place shape."""
    win = window()
    writes = []
    monkeypatch.setattr(win, "_update_config",
                        lambda **kw: writes.append(kw), raising=False)
    own = [win.fan_prebuild] + list(win._interactive_switches) \
        + list(win._saved_look_combos)
    snap = win._capture_ui_state()
    for tab in win._UI_STATE_TABS:
        keys = dict(win._ui_state_slots(tab))
        for w in own:
            if w in keys:
                assert keys[w] not in snap[tab], \
                    f"{keys[w]} is saved in the picker snapshot too"
    assert "@fan_prebuild" not in snap["Regional Maps"]

    win.fan_prebuild.blockSignals(True)
    win.fan_prebuild.setChecked(False)
    win.fan_prebuild.blockSignals(False)
    win.fan_prebuild_enabled = False
    stale = {"Regional Maps": {"@fan_prebuild": ["check", True]}}
    win._apply_ui_state(stale)                # a stale close, or a preset
    _settle(50)
    assert not win.fan_prebuild.isChecked(), "a stale snapshot turned it back on"
    assert not win.fan_prebuild_enabled
    assert not [w for w in writes if "fan_prebuild_enabled" in w]
