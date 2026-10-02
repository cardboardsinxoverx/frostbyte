"""Picker-state persistence: a saved snapshot has to land back on the widget it
came from.

THE BUG THIS PINS. Snapshots used to be one flat list per tab, replayed by
index. Qt does not hand the children back in a fixed order: a QTabWidget raises
its current page, which moves that page to the end of its parent's children
list, so on Satellite & Radar the capture order flipped with whichever sub-tab
was open. Written on the Satellite sub-tab and replayed on the Radar one, every
radar value landed on a satellite picker.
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
import json
import os

import pytest
from PyQt6.QtCore import QTimer, QEventLoop
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QLineEdit,
                             QWidget)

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
    cap = win._capture_ui_state()[tab]
    # a widget whose state is saved elsewhere (the NEXRAD Smooth switch) is a
    # slot the capture leaves out, as the old format left it out
    return [list(cap[k]) for _, k in win._ui_state_slots(tab) if k in cap]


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
    win.conus_sector.setCurrentText("Southeast")
    snap = win._capture_ui_state()
    win.conus_sector.setCurrentText("CONUS")
    win._apply_ui_state(snap)
    assert win.conus_sector.currentText() == "Southeast"


@pytest.mark.parametrize("saved", ["MW", "SPC: Midwest"])
def test_a_retired_sector_spelling_still_lands_on_its_box(saved):
    """The CONUS rows used to offer every sector three times over -- "MW",
    "SPC: Midwest" and "Midwest", all one box. Only the place name is left,
    and a session saved under either of the other two has to come back on
    the Midwest rather than silently on CONUS."""
    win = window()
    win.conus_sector.setCurrentText("CONUS")
    win._apply_ui_state({"Regional Maps": {"@conus_sector": ["combo", saved]}})
    assert win.conus_sector.currentText() == "Midwest"
    win.conus_sector.setCurrentText("CONUS")


def test_that_rewrite_does_not_reach_the_satellite_sectors():
    """...and it is the sector rows' rename, not the window's. Satellite &
    Radar's "Midwest" is the COD crop, a different box from the SPC sector of
    the same name -- so a table that turns "MW" into "Midwest" must not be
    consulted for that picker. Pinned with a value the satellite menu DOES
    list, since a miss would pass this either way."""
    win = window()
    win.sat_bird.setCurrentText("GOES-East (GOES-19)")
    _settle()
    assert win.sat_sector.findText("Midwest") >= 0
    win.sat_sector.setCurrentText("Midwest")
    snap = win._capture_ui_state()
    win.sat_sector.setCurrentText("CONUS")
    win._apply_ui_state(snap)
    assert win.sat_sector.currentText() == "Midwest"
    # ...and the sector rows' own table is not reachable from here at all.
    assert "@sat_sector" not in frostbyte_gui._RENAMED_BY_KEY


# --------------------------------------------------------------------------
# a settings.json written by a released build still restores
# --------------------------------------------------------------------------
# Every test above builds its snapshot from THIS build's layout, so a change
# that moves a path-keyed widget, or unparents a named one, passes all of them
# and is found only when somebody upgrades. The forecast model pick, the map
# panels' hover box and typed time zones all got through that way.
#
# The fixture beside this file is the settings.json the released 0.4.0 build
# (95032de) wrote through its own capture and close, after a harness had moved
# every picker off its default: each combo to its last item, each switch
# flipped, each empty field filled with KATL, and the forecast card pinned to
# CONUS, HRRR and a listed cycle. It holds no credentials and no paths. One
# value differs from what the harness left: interactive_mode. The harness wrote
# it True after the walk had switched Interactive off, and 0.4.0 writes that
# key on every toggle, so a file 0.4.0 wrote on its own never disagrees with
# its switches.
SETTINGS_040 = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "test_ui_state_settings_040.json")   # ships beside this test

_SAT_PANEL = ("QTabWidget@0/QStackedWidget@sib:0/QWidget@tab:Satellite"
              "/SatSectorMapPanel@1")
_RADAR_PANEL = ("QTabWidget@0/QStackedWidget@sib:0/QWidget@tab:Radar"
                "/RadarMapPanel@1")
_MESO_FHR_TWIN = ("QTabWidget@1/QStackedWidget@sib:0/QWidget@tab:Tropical"
                  "/QScrollArea@0.0/QWidget@sib:0/QWidget@sib:0/QWidget@0"
                  "/QWidget@1/QWidget@3/QComboBox@2/QLineEdit@sib:0")
_DTG_ZONE_TWIN = "QFrame@7/QWidget@2/QComboBox@3/QLineEdit@sib:0"

# The line edit inside an editable combo has no attribute of its own, so 0.4.0
# keyed it by layout path. Each one sat inside the combo named here.
_TWINS_040 = {
    ("Satellite & Radar",
     "QTabWidget@0/QStackedWidget@sib:0/QWidget@tab:Satellite/QScrollArea@0"
     "/QWidget@sib:0/QWidget@sib:0/QFrame@0/QWidget@2/QComboBox@2"
     "/QLineEdit@sib:0"): "sat_storm",
    ("Specialty Plots", _MESO_FHR_TWIN): "meso_fhr",
    ("Utilities", "QFrame@1/QWidget@3/QComboBox@1/QLineEdit@sib:0"):
        "nwstext_type",
    ("Utilities", _DTG_ZONE_TWIN): "dtg_zone",
}

# Values changed on top of the file (never keys), for the two breaks its
# mechanical choices cannot show.
CHOICES_040 = {
    # Every switch was flipped, so both boxes on each map panel read False,
    # and a value restored one box over looks exactly like one restored home.
    # Each panel gets one of the two mixed choices a real user makes.
    "Satellite & Radar": {
        f"{_SAT_PANEL}/QCheckBox@6.0": ["check", True],    # Generate on pick
        f"{_SAT_PANEL}/QCheckBox@6.1": ["check", False],   # hover preview
        f"{_RADAR_PANEL}/QCheckBox@6.0": ["check", False],
        f"{_RADAR_PANEL}/QCheckBox@6.1": ["check", True],
    },
    # Every zone and hour came off its menu, and the combo's own key carries
    # one of those alone. A TYPED value is not in the menu, so only the line
    # edit's key brought it back; 0.4.0 wrote it under both keys, as here.
    "Specialty Plots": {"@meso_fhr": ["combo", "3"],
                        _MESO_FHR_TWIN: ["line", "3"]},
    "Utilities": {"@dtg_zone": ["combo", "Asia/Kolkata"],
                  _DTG_ZONE_TWIN: ["line", "Asia/Kolkata"]},
}

# Where _load_settings puts each top-level key the file carries.
TOP_LEVEL_040 = {
    "interactive_mode": "_interactive_pref",
    "saved_look": "_saved_look_pref",
    "preview_first": "preview_first",
    "goes_prefetch_enabled": "goes_prefetch_enabled",
    "jobs_collapsed": "_jobs_collapsed",
    "ai_backend": "ai_backend",
    "update_check_enabled": "update_check_enabled",
    "recent_products": "_recent_products",
    "job_durations": "_job_durations",
    "map_popout": "_map_popout",
}

# Keys whose widget a deliberate change removed. The reason names the commit.
_RAIL_ANIMATION = ("6979e6b removed the rail's Animate / Frames / FPS row: "
                   "Generate makes the still, the player makes the loop")
_GENERATE_ON_PICK = ("6979e6b removed Generate-on-pick from the map panels: "
                     "Generate is one press on the map itself")
_HOVER_PREVIEW = ("'Preview sector on hover' left the map panels on "
                  "2026-09-24: it drilled in exactly as a click does")
_SAT_SOURCE = ("the rail's Source picker is gone: a geostationary floater is "
               "drawn from SLIDER tiles, always -- the RAMMB passthrough the "
               "other two settings chose could carry neither GLM nor the "
               "simple look (see _selected_source)")
_POLAR_SECTORS = ("the plate-carree Arctic and Antarctic sectors are gone "
                  "(2026-09-20): a pole is the round circumpolar chart, so "
                  "both polar regions lost their domain pickers, the box-map "
                  "dialogs behind them, and the product catalogs of the "
                  "adapters that drew the cuts")
RETIRED_040 = {
    "Regional Maps": {
        "@arc_domain": _POLAR_SECTORS,
        "@ant_domain": _POLAR_SECTORS,
        "@fcst_arc_domain": _POLAR_SECTORS,
        "@fcst_ant_domain": _POLAR_SECTORS,
    },
    "Satellite & Radar": {
        "@sat_source": _SAT_SOURCE,
        "@sat_animate_switch": _RAIL_ANIMATION,
        "@sat_frames": _RAIL_ANIMATION,
        "@sat_fps": _RAIL_ANIMATION,
        "@radar_animate": _RAIL_ANIMATION,
        "@radar_frames": _RAIL_ANIMATION,
        "@radar_fps": _RAIL_ANIMATION,
        f"{_SAT_PANEL}/QCheckBox@6.0": _GENERATE_ON_PICK,
        f"{_RADAR_PANEL}/QCheckBox@6.0": _GENERATE_ON_PICK,
        f"{_SAT_PANEL}/QCheckBox@6.1": _HOVER_PREVIEW,
        f"{_RADAR_PANEL}/QCheckBox@6.1": _HOVER_PREVIEW,
    },
}

# Keys that fail today because of an open audit item. These are bugs, not
# retirements: each maps to the item that fixes it, and the test fails once
# the key restores, so the entry goes when the fix lands.
PENDING_040 = {
    # ed3ac04a (the hidden model combo), e7f7213d (hover in Generate-on-pick's
    # old slot) and 5f19c1d3 (the players' depth and interval) all landed with
    # the punch-list clusters, and their keys restore now.
    # a typed value restores only through the line edit's path, which moved
    "Specialty Plots": {"@meso_fhr": "303d6863", _MESO_FHR_TWIN: "303d6863"},
    "Utilities": {"@dtg_zone": "303d6863", _DTG_ZONE_TWIN: "303d6863"},
}

# Widgets that are still here but that the picker snapshot deliberately skips
# (fb_state_skip): their value lives in a settings key of its own, so letting
# the snapshot restore it too would let a stale snapshot -- or a preset -- turn
# a switch back on behind the reader. Held both ways: a key here that starts
# restoring through the snapshot is a failure, and so is one that quietly
# stops being honored by its own settings key (the tests below cover that
# half).
OWN_KEY_040 = {
    "Regional Maps": {
        "QCheckBox@0.0": "3dbf7423 -- the fan Pre-build switch keeps "
                         "fan_prebuild_enabled",
        "QComboBox@0.3": "3dbf7423 -- the Saved-look combo keeps its own key",
    },
    "Specialty Plots": {
        "@interactive_mode": "3dbf7423 -- the Interactive switch keeps its "
                             "own key",
    },
}

# Values the restore skips on purpose because the menu does not list them at
# launch: since 6ee89a1 only a label still in the menu is restored, so a stale
# one is never forced. Held both ways: restored, or listed and still not
# restored, is a failure.
_POLAR_CATALOG = ("the polar rows draw the round circumpolar chart now "
                  "(2026-09-20), and that engine has ten products -- 0.4.0's "
                  "pick came from the plate-carree adapter's fifty and is "
                  "not in this menu")
UNLISTED_040 = {
    "Regional Maps": {
        "@fcst_run": "cycles are listed only once ⟳ asks the model server; "
                     "0.4.0 dropped this pin on its own relaunch as well",
        "@arc_map_group": _POLAR_CATALOG,
        "@arc_map_type": _POLAR_CATALOG,
        "@ant_map_group": _POLAR_CATALOG,
        "@ant_map_type": _POLAR_CATALOG,
    },
}

# Values a released file still names correctly, under a label this build has
# since RENAMED: saved -> what the widget reads once the migration in
# _apply_ui_state has had it. 0.4.0's CONUS rows were parked on "SE", one of
# three spellings of the Southeast the sector pickers then offered; only the
# place name is left. Not a pass by exception -- a rename that quietly stops
# migrating restores nothing and still fails, and one that starts reading its
# old label again fails too.
RENAMED_040 = {
    "Regional Maps": {
        "@conus_sector": "Southeast",
        "@conus_past_sector": "Southeast",
        "@fcst_sector": "Southeast",
    },
    # 2026-09-23: menus that were the engine's argv ("bands", "grayline")
    # show words now and carry the code as item data (_code_combo).
    "Specialty Plots": {
        "@spacewx_hemi": "Both",
        "@spacewx_chart": "HF band conditions",
        "@radiohf_product": "Gray line",
        "@windrose_source": "Blend",
    },
}


def _checkbox_saying(root, text):
    """The one checkbox under `root` that reads `text`, or None."""
    hits = [c for c in root.findChildren(QCheckBox)
            if c.text().replace("&&", "&") == text]
    assert len(hits) <= 1, f"{len(hits)} checkboxes read {text!r}"
    return hits[0] if hits else None


def _regional_saved_look(win):
    page = win._tab_pages["Regional Maps"]
    hits = [cb for cb in win._saved_look_combos if page.isAncestorOf(cb)]
    assert len(hits) <= 1, f"{len(hits)} Saved-look combos on the page"
    return hits[0] if hits else None


def _loop_depth(win):
    """The 0.4.0 player's depth label for the loop depth this build keeps."""
    return lambda: f"{win._satrad_loop_frames} f"


def _loop_interval(win):
    """The 0.4.0 player's interval label for the interval this build keeps."""
    return lambda: ("all" if win._satrad_loop_stride == 1
                    else f"{win._satrad_loop_stride}n")


# What each 0.4.0 path key named, found in this build by something that does
# not move with the layout. A map-panel checkbox is found by its own words,
# so a retired one comes back None rather than naming whatever took its slot.
PATHS_040 = {
    ("Regional Maps", "QCheckBox@0.0"): lambda win: _checkbox_saying(
        win._tab_pages["Regional Maps"],
        "Live figures — view the chart in the app instead of saving a PNG"),
    ("Regional Maps", "QComboBox@0.3"): _regional_saved_look,
    ("Satellite & Radar", f"{_SAT_PANEL}/QComboBox@0.1"):
        lambda win: win.sat_map_panel.bird_combo,
    ("Satellite & Radar", f"{_RADAR_PANEL}/QComboBox@0.2"):
        lambda win: win.radar_map_panel.grid_combo,
}
for _attr, _panel in (("sat_map_panel", _SAT_PANEL),
                      ("radar_map_panel", _RADAR_PANEL)):
    for _slot, _words in (("6.0", "Generate immediately on pick"),
                          ("6.1", "Preview sector on hover")):
        PATHS_040[("Satellite & Radar", f"{_panel}/QCheckBox@{_slot}")] = (
            lambda win, a=_attr, t=_words: _checkbox_saying(getattr(win, a), t))
    PATHS_040[("Satellite & Radar",
               f"{_panel}/MapPlayerControls@4/QComboBox@6")] = _loop_depth
    PATHS_040[("Satellite & Radar",
               f"{_panel}/MapPlayerControls@4/QComboBox@7")] = _loop_interval

# _load_settings exports these; the test puts them back.
_ENV_FROM_SETTINGS = ("EUMETSAT_KEY", "EUMETSAT_SECRET", "PPS_EMAIL",
                      "ANTHROPIC_API_KEY",
                      "FROSTBYTE_BRIEFING_MODEL", "FROSTBYTE_AI_MODEL",
                      "FROSTBYTE_AI_BACKEND", "FROSTBYTE_LLM_MODEL_NAME")


def _named_040(win, tab, key):
    """What a 0.4.0 key named: a widget, a reader for the setting that took
    over a removed dial's value, or None when nothing is left to name."""
    if (tab, key) in _TWINS_040:
        return getattr(win, _TWINS_040[(tab, key)]).lineEdit()
    if (tab, key) in PATHS_040:
        return PATHS_040[(tab, key)](win)
    assert key.startswith("@"), (
        f"{tab} › {key}: a 0.4.0 path key with no entry in PATHS_040; "
        f"say which widget it named")
    w = getattr(win, key[1:], None)
    return w if isinstance(w, (QComboBox, QCheckBox, QLineEdit)) else None


def _read(target):
    if isinstance(target, QComboBox):
        return target.currentText()
    if isinstance(target, QCheckBox):
        return bool(target.isChecked())
    if isinstance(target, QLineEdit):
        return target.text()
    return target()


def _clear(w, saved):
    """Take `w` off its saved value with its signals blocked, so no cascade
    runs and nothing starts. Text is emptied outright: a storm that an earlier
    test typed into the Satellite card is what the restore's own handlers
    would go and probe tcweb for. A switch or a menu pick is moved only when
    it already shows the saved value, which would pass whether or not its key
    restored anything."""
    w.blockSignals(True)
    try:
        if isinstance(w, QLineEdit):
            w.setText("")
        elif isinstance(w, QComboBox) and w.isEditable():
            w.setEditText("")
        elif isinstance(w, QComboBox) and w.currentText() == saved:
            other = [i for i in range(w.count()) if w.itemText(i) != saved]
            if other:
                w.setCurrentIndex(other[0])
        elif isinstance(w, QCheckBox) and w.isChecked() == saved:
            w.setChecked(not saved)
    finally:
        w.blockSignals(False)


def _launch_on(win, data, tmp_path):
    """Load `data` as settings.json and restore it the way a launch does:
    _load_settings, then _restore_ui_state. Returns what each top-level key
    loaded as, and for each picker key (named, value now, value listed)."""
    cfg = tmp_path / "settings.json"
    cfg.write_text(json.dumps(data), encoding="utf-8")
    with pytest.MonkeyPatch.context() as mp:
        # Every write the restore's own handlers make lands here too.
        mp.setattr(win, "_config_dir", lambda: str(tmp_path))
        mp.setattr(win, "_config_path", lambda: str(cfg))
        unset = object()
        for attr in TOP_LEVEL_040.values():
            setattr(win, attr, unset)
        win._load_settings()
        loaded = {k: getattr(win, a) for k, a in TOP_LEVEL_040.items()}

        named = {}
        for tab, entries in data["ui_state"].items():
            for key, (_kind, saved) in entries.items():
                target = named[(tab, key)] = _named_040(win, tab, key)
                if isinstance(target, QWidget):
                    _clear(target, saved)
        win._restore_ui_state()
        _settle(300)
        got = {}
        for (tab, key), target in named.items():
            saved = data["ui_state"][tab][key][1]
            listed = (not isinstance(target, QComboBox)
                      or target.findText(str(saved)) >= 0)
            got[(tab, key)] = (target,
                               None if target is None else _read(target),
                               listed)
    return loaded, got


def test_the_0_4_0_lists_name_only_keys_the_file_has():
    """RETIRED, PENDING and UNLISTED name keys the 0.4.0 file really has, no
    key sits on two of them, CHOICES_040 edits values and never adds a key,
    and every top-level key is accounted for."""
    with open(SETTINGS_040, encoding="utf-8") as f:
        data = json.load(f)
    ui = data["ui_state"]
    assert set(data) == set(TOP_LEVEL_040) | {"ui_state"}
    seen = set()
    for table in (RETIRED_040, PENDING_040, UNLISTED_040, OWN_KEY_040,
                  CHOICES_040, RENAMED_040):
        for tab, keys in table.items():
            for key in keys:
                assert key in ui.get(tab, {}), f"{tab} › {key} is not in the file"
                if table not in (CHOICES_040, RENAMED_040):
                    assert (tab, key) not in seen, f"{tab} › {key} listed twice"
                    seen.add((tab, key))
    for tab, key in list(_TWINS_040) + list(PATHS_040):
        assert key in ui.get(tab, {}), f"{tab} › {key} is not in the file"


def test_a_settings_file_written_by_0_4_0_restores_every_key_it_still_can(
        tmp_path):
    """Load the released build's settings.json the way a launch does, and
    hold every key to one of five outcomes: its value is back on the widget
    it named; that widget is gone by a commit named on RETIRED_040; an open
    item on PENDING_040 is why it fails; the widget keeps its own settings key
    and the snapshot skips it on purpose (OWN_KEY_040); or the menu does not
    list the value at launch (UNLISTED_040). A pending key that starts restoring fails too,
    so the list cannot outlive the fixes it waits on."""
    win = window()
    with open(SETTINGS_040, encoding="utf-8") as f:
        data = json.load(f)
    for tab, edits in CHOICES_040.items():
        data["ui_state"][tab].update(edits)

    with pytest.MonkeyPatch.context() as env:
        for name in _ENV_FROM_SETTINGS:
            if name in os.environ:
                env.setenv(name, os.environ[name])
            else:
                env.delenv(name, raising=False)
        try:
            loaded, got = _launch_on(win, data, tmp_path)
        finally:
            # This run's own settings again. The pickers stay on 0.4.0's:
            # putting the earlier ones back switches Tropical Auto on, and
            # its first tick fetches storms off the network on a thread
            # that is still running when the interpreter exits.
            win._load_settings()

    problems = [f"top level › {k}: saved {data[k]!r}, loaded {v!r}"
                for k, v in loaded.items() if v != data[k]]
    for (tab, key), (target, value, listed) in got.items():
        saved = data["ui_state"][tab][key][1]
        where = f"{tab} › {key}"
        restored = target is not None and value == saved
        if key in RETIRED_040.get(tab, {}):
            if target is not None:
                problems.append(f"{where} is on RETIRED_040 but still names "
                                f"a live {type(target).__name__}")
        elif key in PENDING_040.get(tab, {}):
            if restored:
                problems.append(f"{where} restores now; remove it from "
                                f"PENDING ({PENDING_040[tab][key]})")
        elif key in OWN_KEY_040.get(tab, {}):
            if restored:
                problems.append(f"{where} restores through the snapshot now; "
                                f"remove it from OWN_KEY_040 "
                                f"({OWN_KEY_040[tab][key]})")
        elif key in UNLISTED_040.get(tab, {}):
            if restored:
                problems.append(f"{where} restores now; remove it from "
                                f"UNLISTED_040")
            elif listed:
                problems.append(f"{where}: {saved!r} is in the menu now and "
                                f"still did not restore (got {value!r})")
        elif key in RENAMED_040.get(tab, {}):
            want = RENAMED_040[tab][key]
            if value == saved:
                problems.append(f"{where}: {saved!r} is a live label again; "
                                f"remove it from RENAMED_040")
            elif value != want:
                problems.append(f"{where}: saved {saved!r}, which this build "
                                f"names {want!r}, restored {value!r}")
        elif target is None:
            problems.append(f"{where}: the widget it named in 0.4.0 is gone; "
                            f"restore the key, or retire it on RETIRED_040 "
                            f"with the commit that removed the widget")
        elif not restored:
            problems.append(f"{where}: saved {saved!r}, restored {value!r}")
    assert not problems, "\n".join(problems)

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
