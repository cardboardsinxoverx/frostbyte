"""Selection boxes on the imagery pickers appear only under the cursor.

The satellite and radar pickers draw their boxes ON TOP of live weather. That
is what you want while aiming at one and clutter the rest of the time — a
dozen cyan rectangles and their labels sitting over exactly the echoes and
cloud tops the map exists to show. The rule pinned here: boxes belong to the
map panel they are drawn on, and they are visible only while the cursor is
over THAT panel.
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
from PyQt6.QtCore import Qt, QPointF
from PyQt6.QtWidgets import QApplication, QGraphicsRectItem

import sector_map
from sector_map import (SectorBoxItem, RegionBoxItem, MesoFootprintItem,
                        MapPanel, SectorMapView)

# Named, for the reason the other GUI test modules give: an unnamed
# QApplication makes the offscreen platform harder to trace when it aborts.
app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Module-level, so a panel outlives the test that built it — construction
# starts a daemon thread rendering the basemap, and collecting the panel out
# from under it lands the emit on a freed _BasemapSignals.
_kept = []

_HIDEABLE = (SectorBoxItem, RegionBoxItem, MesoFootprintItem)

_SATS = {"Test bird": {"pos": "", "prods": {2: "Red Visible"}, "sectors": {
    "CONUS": "composite_conus",
    "SPC: Southeast": "composite_se",
    "Full Disk": "goes_east_fd",
}}}


def _quiet(panel):
    """Open the deferred-fetch gate and stub every live fetch: a panel shown in
    a test must not start reaching for GOES or NOAA."""
    panel._live = True
    panel._pend.clear()
    panel._start_imagery = lambda *a, **k: None
    panel._show_selected = lambda *a, **k: None
    panel._refresh_imagery = lambda *a, **k: None
    return panel


@pytest.fixture
def sat():
    p = _quiet(sector_map.SatSectorMapPanel(None, _SATS, "Test bird"))
    _kept.append(p)
    p.show()
    app.processEvents()
    return p


def _boxes(panel):
    return [i for i in panel.scene.items() if isinstance(i, _HIDEABLE)]


def _visible(panel):
    return [i for i in _boxes(panel) if i.isVisible()]


def _panels(panel):
    return [p for p in panel._live_map_panels if not p._cancelled]


# --- the rule --------------------------------------------------------------
def test_boxes_are_gone_when_the_cursor_is_off_the_map(sat):
    """The whole point: a resting cursor leaves the imagery unobstructed."""
    assert _boxes(sat), "fixture drew no boxes — the test proves nothing"
    sat._hover_boxes_update(None)
    assert _visible(sat) == []


def test_boxes_come_back_when_the_cursor_is_over_the_map(sat):
    sat._hover_boxes_update(None)
    sat._hover_boxes_update(_panels(sat)[0].scene_rect().center())
    assert len(_visible(sat)) == len(_boxes(sat))


def test_hovering_one_panel_leaves_the_others_alone():
    """Per panel, not per scene. The radar index is a CONUS map with four
    OCONUS insets under it; hovering Alaska must not light up the lower 48."""
    rad = _quiet(sector_map.RadarMapPanel())
    _kept.append(rad)
    rad.show()
    app.processEvents()

    panels = _panels(rad)
    assert len(panels) > 1, "no insets on this scene — nothing to keep apart"
    main = rad._main
    insets = [p for p in panels if p is not main]

    rad._hover_boxes_update(main.scene_rect().center())
    on_main = set(_visible(rad))
    rad._hover_boxes_update(insets[0].scene_rect().center())
    on_inset = set(_visible(rad))

    assert on_main and on_inset
    assert not (on_main & on_inset)      # no box answers to both panels


def test_a_box_belongs_to_the_panel_holding_it(sat):
    """Ownership is geometric — the panel whose rect contains the box's centre.
    Nothing outside the hovered panel's footprint may be showing."""
    panel = _panels(sat)[0]
    sat._hover_boxes_update(panel.scene_rect().center())
    rect = panel.scene_rect()
    for it in _visible(sat):
        assert rect.contains(it.sceneBoundingRect().center()), it


# --- what must NOT be hidden ----------------------------------------------
def test_a_drilled_in_frame_draws_no_box_of_its_own():
    """The sector you drilled INTO gets no outline. It used to get a dotted
    rectangle inset in the frame's padding, on the argument that it marked
    where Generate crops; over live imagery it read as something IN the
    weather. Nothing but the degree labels is left on a drilled-in frame."""
    rad = _quiet(sector_map.RadarMapPanel())
    _kept.append(rad)
    rad.show()
    app.processEvents()
    assert rad.enter_zoom("chase"), "could not drill in — test proves nothing"
    app.processEvents()

    assert rad._box_item("chase") is None
    assert not [i for i in rad.scene.items()
                if isinstance(i, QGraphicsRectItem)
                and i.pen().style() == Qt.PenStyle.DotLine]


def test_the_graticule_survives_the_boxes_hiding():
    """The graticule is not a target to aim at, so it has no business
    disappearing with the boxes when the cursor leaves the map. Its lines are
    DASHED, which is what keeps them reading as scaffolding rather than as one
    more thing drawn in the weather."""
    rad = _quiet(sector_map.RadarMapPanel())
    _kept.append(rad)
    rad.show()
    app.processEvents()
    assert rad.enter_zoom("chase"), "could not drill in — test proves nothing"
    app.processEvents()

    wrap, dash, halo, ink = rad._main._grat_items
    assert not dash.path().isEmpty(), "no meridians or parallels drawn"
    assert not ink.path().isEmpty(), "no degrees written"
    assert dash.pen().style() != Qt.PenStyle.SolidLine
    assert dash.pen().dashPattern() == wrap.pen().dashPattern()
    rad._hover_boxes_update(None)
    for it in (wrap, dash, halo, ink):
        assert it.isVisible()
        assert not isinstance(it, _HIDEABLE)


def test_hiding_boxes_does_not_move_the_view(sat):
    """itemsBoundingRect drives fit_all. If it changed with visibility, the map
    would jump a little every time the cursor crossed its edge."""
    sat._hover_boxes_update(_panels(sat)[0].scene_rect().center())
    shown = sat.scene.itemsBoundingRect()
    sat._hover_boxes_update(None)
    assert sat.scene.itemsBoundingRect() == shown


# --- the side list ---------------------------------------------------------
def test_the_side_list_holds_the_boxes_up_while_it_is_hovered(sat):
    """Hovering a list row highlights that sector's box (on_side_hover). The
    cursor is over the LIST, not the map, so without the hold the reveal would
    have just hidden the box the highlight is about."""
    sat._hover_boxes_update(None)
    assert _visible(sat) == []

    sat._hover_boxes_hold(True)
    assert len(_visible(sat)) == len(_boxes(sat))
    # And a cursor wandering the list can't undo it.
    sat._hover_boxes_update(None)
    assert len(_visible(sat)) == len(_boxes(sat))

    sat._hover_boxes_hold(False)
    sat._hover_boxes_update(None)
    assert _visible(sat) == []


# --- opt-in ----------------------------------------------------------------
def test_only_the_imagery_pickers_hide_their_boxes():
    """The station, route, gauge and state maps have no imagery underneath and
    their markers ARE the content. Hiding those leaves an empty map with
    nothing to aim at, so they must not opt in."""
    assert sector_map.SatSectorMapDialog.hover_boxes is True
    assert sector_map.RadarMapDialog.hover_boxes is True
    for cls in (sector_map.StationMapDialog, sector_map.RouteMapDialog,
                sector_map.GaugeMapDialog, sector_map.StateMapDialog,
                sector_map.ForecastDomainDialog, sector_map.SimpleBoxMapDialog):
        assert cls.hover_boxes is False, cls.__name__


def test_a_dialog_that_opted_out_is_never_touched():
    """_hover_boxes_update on an opted-out dialog is a no-op, not a hide."""
    class _Plain(sector_map._BaseMapDialog):
        pass
    assert _Plain.hover_boxes is False
    d = _Plain(None, "plain")
    _kept.append(d)
    d._apply_hover_boxes = lambda *a, **k: pytest.fail("touched an opted-out map")
    d._hover_boxes_update(None)
    d._hover_boxes_update(QPointF(0, 0))
    d._hover_boxes_invalidate()


# --- the view drives it ----------------------------------------------------
def test_leaving_the_view_puts_the_boxes_away(sat):
    """The cursor can leave the map without a final mouse-move inside it —
    straight off the widget — so leaveEvent has to be wired too."""
    sat._hover_boxes_update(_panels(sat)[0].scene_rect().center())
    assert _visible(sat)
    assert hasattr(SectorMapView, "leaveEvent")
    sat.view.leaveEvent(None)
    assert _visible(sat) == []
