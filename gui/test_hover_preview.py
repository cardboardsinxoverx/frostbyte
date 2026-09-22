"""Resting the cursor on a sector box drills the imagery panel into it.

College of DuPage's sector map fades a highlight onto whichever box the cursor
is over. It cannot do more than that: their map is a drawing of coastlines, so
the highlight is the whole answer. Ours is the live imagery, so the same
gesture can answer the real question — what does that sector actually hold —
by drilling in: reframed on the box, loop refetched at its own extent.

The rules pinned here are the ones that keep it from being a nuisance. A hover
must not cost a fetch unless the cursor MEANT it: it has to be over the map
(not the side list), it has to stop, and a frame that moves under a still
cursor must not drill again on its own.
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
import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtWidgets import QApplication

import sector_map
from sector_map import (SectorBoxItem, MesoFootprintItem,
                        StormFootprintItem)

app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Module-level, for the reason test_map_hover.py gives: construction starts a
# daemon thread rendering the basemap, and collecting the panel out from under
# it lands the emit on a freed _BasemapSignals.
_kept = []

# Real catalog keys, so the boxes and the drill-down are the ones the app has.
_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
    "SPC: Central Plains": "east_cplains",
    "Florida": "florida",
    "Full Disk": "goes_east_fd",
    "Meso-1 (floater)": "east_meso1",
}}}


def _full_label(btn):
    """What a sector row SAYS, before the column's width cuts it with "…"
    (SideButton elides to fit and keeps the whole label for its tooltip)."""
    return getattr(btn, "_raw_text", None) or btn.text()


def _quiet(panel):
    """Open the deferred-fetch gate and stub every live fetch: a panel built in
    a test must not reach for GOES."""
    panel._live = True
    panel._pend.clear()
    panel._start_imagery = lambda *a, **k: None
    panel._show_selected = lambda *a, **k: None
    panel._refresh_imagery = lambda *a, **k: None
    panel._start_meso_fetch = lambda *a, **k: None
    return panel


@pytest.fixture
def sat():
    p = _quiet(sector_map.SatSectorMapPanel(None, _SATS, "Test bird"))
    _kept.append(p)
    p.show()
    app.processEvents()
    # The fixture's bird opens on one region, which is the level that draws the
    # boxes; that is the state the feature is about (a section already picked).
    return p


def _a_box(panel):
    for it in panel.scene.items():
        if isinstance(it, SectorBoxItem):
            return it
    pytest.skip("no sector box on this fixture — nothing to hover")


def _on_map(panel, yes=True):
    """Pin _cursor_on_map, which reads the real pointer. Offscreen Qt has no
    pointer to speak of, and the rule under test is 'the map, not the list'."""
    panel._cursor_on_map = lambda: yes


def _moved(panel):
    """Forget where the last hover drill happened, i.e. the cursor has moved."""
    panel._hover_drilled_at = None


# --- the behavior ----------------------------------------------------------
def test_resting_on_a_box_drills_into_it(sat):
    box = _a_box(sat)
    _on_map(sat)
    sat.on_hover(box)
    assert sat._zoom is None, "drilled on contact — the dwell did nothing"
    sat._hover_preview_fire()
    assert sat._zoom is not None and sat._zoom[0] == box.key


def test_the_dwell_is_a_timer_not_a_promise(sat):
    """on_hover arms; only the timer firing may move the map."""
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    t = sat._hover_preview_timer
    assert t.isActive() and t.isSingleShot()
    assert 0 < t.interval() <= 1000


def test_a_moving_cursor_re_arms_instead_of_drilling(sat):
    """hoverEnterEvent fires once, on the way in, so the dwell would otherwise
    be 'time since crossing the edge' — and a slow sweep across a CONUS-sized
    box clears it without the cursor ever pausing."""
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    sat._hover_armed_at = QPoint(-9999, -9999)      # "the pointer has moved"
    sat._hover_preview_fire()
    assert sat._zoom is None, "drilled mid-stroke"
    assert sat._hover_preview_timer.isActive(), "gave up instead of re-arming"

    sat._hover_preview_fire()                       # now it has come to rest
    assert sat._zoom is not None


def test_leaving_the_box_disarms_it(sat):
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    sat.on_hover(None)
    assert not sat._hover_preview_timer.isActive()
    sat._hover_preview_fire()            # a stale timer must not drill either
    assert sat._zoom is None


# --- what must NOT cost a fetch -------------------------------------------
def test_the_side_list_does_not_drill(sat):
    """on_hover is how the side list lights a row's box (on_side_hover). The
    cursor is over the LIST, and scrolling 22 rows is not 22 loop fetches."""
    _on_map(sat, False)
    sat.on_hover(_a_box(sat))
    sat._hover_preview_fire()
    assert sat._zoom is None


def test_a_still_cursor_is_not_a_second_drill(sat):
    """A drill rebuilds the scene, which can drop a fresh box under a cursor
    that never moved — and that box would dwell, and drill, and so on down.
    Only a cursor that has actually gone somewhere may drill again."""
    key = _a_box(sat).key
    _on_map(sat)
    sat.on_hover(sat._box_item(key))
    sat._hover_preview_fire()
    assert sat._zoom is not None and sat._zoom[0] == key

    # Back out, then re-arm from the same pixel — the rebuild-under-the-cursor
    # case, which must be refused however inviting the box looks.
    sat.exit_zoom()
    sat.on_hover(sat._box_item(key))
    sat._hover_preview_fire()
    assert sat._zoom is None, "drilled again without the cursor moving"

    # ...and once it HAS moved, the next rest is honored.
    _moved(sat)
    sat.on_hover(sat._box_item(key))
    sat._hover_preview_fire()
    assert sat._zoom is not None and sat._zoom[0] == key


def test_the_toggle_turns_it_off(sat):
    """It is a behavior change to the core gesture; it gets an off switch."""
    assert sat.hover_chk.isChecked(), "should ship on — it is what was asked for"
    sat.hover_chk.setChecked(False)
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    assert not getattr(sat, "_hover_preview_timer", None) \
        or not sat._hover_preview_timer.isActive()
    sat._hover_preview_fire()
    assert sat._zoom is None


def test_a_region_tile_is_not_a_drill_target(sat):
    """Opening a region is navigation with a menu behind it. A cursor resting
    on the index while its owner reads the side list must not walk into one."""
    assert sector_map.RegionBoxItem not in sat._HOVER_DRILLABLE
    assert set(sat._HOVER_DRILLABLE) == {SectorBoxItem, MesoFootprintItem,
                                         StormFootprintItem}


# --- a preview is not a pick ----------------------------------------------
def test_a_hover_drill_does_not_claim_the_selection(sat):
    """The selection is what Generate renders and what the card's combos hold.
    A cursor passing over a box has said nothing about either."""
    sat.show_sector("composite_conus", "CONUS")
    before = sat._sel
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    sat._hover_preview_fire()
    assert sat._zoom is not None, "did not drill — test proves nothing"
    assert sat._zoom[0] != before[0]
    assert sat._sel == before, "a hover moved the selection"


def test_the_caption_names_the_frame_not_the_selection(sat):
    """'Drilled in' has to name the sector the loop is actually fetched for,
    however you got there."""
    sat.show_sector("composite_conus", "CONUS")
    _on_map(sat)
    box = _a_box(sat)
    label = box.label
    sat.on_hover(box)
    sat._hover_preview_fire()
    assert label in sat._sel_note(*sat._sel)


def test_a_product_change_leaves_a_hover_frame_alone(sat):
    """Every product change re-syncs the whole card through show_sector. If
    that popped the frame, stepping the channel would throw you back out to the
    region each time."""
    sat.show_sector("composite_conus", "CONUS")
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    sat._hover_preview_fire()
    framed = sat._zoom
    assert framed is not None

    sat.show_sector("composite_conus", "CONUS")     # same sector, new channel
    assert sat._zoom is not None and sat._zoom[0] == framed[0]


def test_a_real_sector_change_still_pops_it(sat):
    """The combos are the truth. Moving the selection somewhere the frame can't
    draw walks the map back out, exactly as it did before."""
    sat.show_sector("composite_conus", "CONUS")
    _on_map(sat)
    sat.on_hover(_a_box(sat))
    sat._hover_preview_fire()
    assert sat._zoom is not None

    other = next(k for k in sat._all_geo
                 if k not in (sat._zoom[0], "composite_conus"))
    sat.show_sector(other, sat._all_geo[other][0])
    assert sat._zoom is None or sat._zoom[0] == other


# --- the floaters, which is the point -------------------------------------
def test_a_live_floater_can_be_drilled_into(sat):
    """A meso floater has no catalog box — it is wherever it is scanning right
    now — and used to be the one sector class you could not get closer to."""
    key = "east_meso1"
    sat._meso_live_boxes = {key: ([-100.0, -92.0, 33.0, 41.0], "1801Z")}
    sat._meso_labels = {key: "Meso-1 (floater)"}
    assert sat.enter_zoom(key)
    assert sat._zoom[0] == key
    assert sat._zoom[1] == "Meso-1 (floater)", "fell back to the bare key"
    assert sat._zoom[2] == [-100.0, -92.0, 33.0, 41.0]


def test_a_drilled_floater_survives_a_rebuild(sat):
    """Its key is not in the fixed catalog, so the 'this bird doesn't carry
    that sector' guard would otherwise bounce every product change back out."""
    key = "east_meso1"
    sat._meso_live_boxes = {key: ([-100.0, -92.0, 33.0, 41.0], "1801Z")}
    sat._meso_labels = {key: "Meso-1 (floater)"}
    assert sat.enter_zoom(key)
    sat._rebuild()
    assert sat._zoom is not None and sat._zoom[0] == key


def test_a_boxless_sector_still_declines(sat):
    """Full disks and hemispheres have no box anywhere. Hovering their side row
    must not reframe the map onto nothing."""
    assert sat.enter_zoom("goes_east_fd") is False
    assert sat._zoom is None


# --- both panels ----------------------------------------------------------
def test_the_radar_panel_has_it_too():
    """The two imagery panels are siblings in every other behavior; the
    machinery lives on the mixin they share."""
    rad = _quiet(sector_map.RadarMapPanel())
    _kept.append(rad)
    rad.show()
    app.processEvents()
    assert rad.hover_chk.isChecked()
    assert hasattr(rad, "_hover_preview_fire")


def test_the_standalone_pickers_do_not():
    """The modal dialogs are pickers you click; only the always-on panels have
    a preview to move."""
    assert not hasattr(sector_map.SatSectorMapDialog, "hover_preview")
    assert hasattr(sector_map.SatSectorMapPanel, "hover_preview")


# --- the floaters on a region page ---------------------------------------
_MESO_SATS = {"GOES-East (test)": {"pos": "", "prods": {2: "Red Visible"},
              "sectors": {
                  "CONUS": "conus", "Florida": "florida", "Texas": "texas",
                  "Canada (National)": "ca_e_national",
                  "Canada: Ontario": "ca_e_ontario",
                  "Canada: Quebec": "ca_e_quebec",
                  "Full Disk": "goes_east_fd",
                  "Mesoscale Floater 1": "east_meso1",
                  "Mesoscale Floater 2": "east_meso2",
              }}}


def _located(lat, lon, half=4.0):
    return {"available": True, "center": (lat, lon), "valid": "18:00Z",
            "sat_id": "19", "box": [lon - half, lon + half,
                                    lat - half, lat + half],
            "corners": [(lon - half, lat - half), (lon + half, lat - half),
                        (lon + half, lat + half), (lon - half, lat + half)]}


def test_the_meso_floaters_ride_the_region_views_too():
    """A mesoscale sector parked over the Plains is exactly what you opened the
    Plains page to aim at, so the floater rows and their live footprints follow
    you into a region the way the storm footprints already do. The whole-disk
    row does not: from inside a region that reads as a sideways step, and it is
    still one click up on the index.

    Reported as "my mesoscale floater logic is gone" (2026-09-20) -- it was on
    the index the whole time, one level above where the looking was happening."""
    p = _quiet(sector_map.SatSectorMapPanel(None, _MESO_SATS, "GOES-East (test)"))
    _kept.append(p)
    p.show()
    app.processEvents()
    assert p._region is None                     # two regions: opens on the index
    assert {"east_meso1", "east_meso2", "goes_east_fd"} <= set(p._side_buttons)

    p._on_meso_ready("GOES-East (test)",
                     {"meso1": _located(37.3, -86.7),
                      "meso2": _located(37.0, -98.9)})
    app.processEvents()
    boxed = lambda: {it.key for it in p.scene.items()
                     if isinstance(it, MesoFootprintItem)}
    assert boxed() == {"east_meso1", "east_meso2"}
    # The row carries where it is pointed right now, not just its name.
    assert "37.3N 86.7W (18:00Z)" in _full_label(p._side_buttons["east_meso1"])

    p.enter_region("CONUS")
    app.processEvents()
    assert p._region == "CONUS"
    assert boxed() == {"east_meso1", "east_meso2"}          # still on the map
    assert {"east_meso1", "east_meso2"} <= set(p._side_buttons)
    assert "goes_east_fd" not in p._side_buttons            # ...but not the disk
    assert "37.3N 86.7W (18:00Z)" in _full_label(p._side_buttons["east_meso1"])

    # A floater scanning somewhere this page cannot see keeps its row and loses
    # its box -- the row is how you aim at it, the box is only the preview.
    p._on_meso_ready("GOES-East (test)",
                     {"meso1": _located(37.3, -86.7),
                      "meso2": _located(-20.0, -40.0)})
    app.processEvents()
    assert boxed() == {"east_meso1"}
    assert "east_meso2" in p._side_buttons
