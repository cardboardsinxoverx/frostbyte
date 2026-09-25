"""Drilling the imagery panel into a sector, and the hover that no longer does.

A click on a sector box reframes the map on it and refetches the loop at its
own extent (enter_zoom). Resting the cursor on a box used to do exactly the
same thing after a short dwell ("Preview sector on hover"); it was a click
with a timer rather than a preview, and it came out on 2026-09-24. Hovering
lights the box and fills the readout, and that is all it does.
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
import time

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


# --- a hover is not a click ------------------------------------------------
def test_the_hover_checkbox_is_gone(sat):
    assert not hasattr(sat, "hover_chk")
    texts = {c.text() for c in sat.findChildren(sector_map.QCheckBox)}
    assert "Preview sector on hover" not in texts


def test_resting_on_a_box_does_not_drill(sat):
    box = _a_box(sat)
    sat.on_hover(box)
    deadline = time.monotonic() + 0.8      # past the old 450 ms dwell
    while time.monotonic() < deadline:
        app.processEvents()
    assert sat._zoom is None, "a hover reframed the map"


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
