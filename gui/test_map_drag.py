"""Drag pans, click still picks — the house mouse verbs on the flat maps.

Evan: "can you make it so i can zoom in on the image and pan around. the
satellite has this too with scroll bars, but it really should be with the
mouse."

He was right that the app already had an answer and that this map was not
using it. Every other picture in the suite -- the live sky, the pick maps,
both browser globes, the matplotlib figure viewer -- says scroll to zoom,
drag to pan, double-click to reset. SectorMapView alone panned on the MIDDLE
button and left Qt's scroll bars on, so the only discoverable way to move a
zoomed map was the bars.

The hard part is not the panning, it is that this map is also the thing you
PICK on, and every target used to fire on the press -- the button was spent
before the hand had moved. So the view holds each left press and only asks a
target to act once the release proves the hand stayed put.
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
from PyQt6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt
from PyQt6.QtGui import QMouseEvent, QWheelEvent
from PyQt6.QtWidgets import QApplication, QGraphicsScene

import sector_map
from sector_map import SectorMapView, SectorBoxItem, RegionBoxItem

app = QApplication.instance() or QApplication(["frostbyte-tests"])

# Views are kept alive for the length of the module (a QGraphicsView whose
# Python reference goes away takes its scene with it mid-test) and then torn
# down deliberately: a shown widget still holding timers when the interpreter
# exits takes Qt down with it, which reads as a suite crash rather than as the
# leak it is.
_kept = []


@pytest.fixture(scope="module", autouse=True)
def _quiet_views():
    yield
    # Hidden, not deleted -- see the note in test_nexrad_zoom.py. A view whose
    # Python reference goes away takes its scene with it, so _kept holds both
    # for the length of the module and they are left for the QApplication.
    for _owner, _scene, v in _kept:
        try:
            v.hide()
        except RuntimeError:
            pass
    app.processEvents()


class _Owner:
    """The half of a dialog the items and the view actually reach."""

    allow_custom_drag = False

    def __init__(self):
        self.picked = []
        self.regions = []
        self.hovered = []
        self.cancelled = 0

    def on_pick(self, key, label):
        self.picked.append((key, label))

    def enter_region(self, name):
        self.regions.append(name)

    def on_hover(self, item):
        self.hovered.append(item)

    def cancel_hover_preview(self):
        self.cancelled += 1


def _map(with_region=False):
    owner = _Owner()
    scene = QGraphicsScene()
    scene.addRect(0, 0, 400, 300)
    box = SectorBoxItem("conus", "CONUS", [-120, -70, 25, 50],
                        QRectF(40, 40, 120, 90), owner)
    scene.addItem(box)
    if with_region:
        scene.addItem(RegionBoxItem("Atlantic", 4, [-80, -10, 0, 40],
                                    QRectF(220, 160, 120, 90), owner))
    v = SectorMapView(scene, owner)
    v.resize(600, 400)
    v.show()
    app.processEvents()
    v.fit_all()
    _kept.append((owner, scene, v))
    return owner, v, box


def _press(v, x, y, button=Qt.MouseButton.LeftButton, mods=Qt.KeyboardModifier.NoModifier):
    v.mousePressEvent(QMouseEvent(
        QEvent.Type.MouseButtonPress, QPointF(x, y), QPointF(x, y),
        button, button, mods))


def _move(v, x, y, button=Qt.MouseButton.LeftButton):
    v.mouseMoveEvent(QMouseEvent(
        QEvent.Type.MouseMove, QPointF(x, y), QPointF(x, y),
        Qt.MouseButton.NoButton, button, Qt.KeyboardModifier.NoModifier))


def _release(v, x, y, button=Qt.MouseButton.LeftButton):
    v.mouseReleaseEvent(QMouseEvent(
        QEvent.Type.MouseButtonRelease, QPointF(x, y), QPointF(x, y),
        button, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))


def _wheel(v, up, n=1):
    pos = QPointF(v.viewport().rect().center())
    for _ in range(n):
        v.wheelEvent(QWheelEvent(
            pos, v.mapToGlobal(pos.toPoint()).toPointF(), QPoint(0, 0),
            QPoint(0, 120 if up else -120), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
    app.processEvents()


def _box_center(v, box):
    return v.mapFromScene(box.sceneBoundingRect().center())


# --- the picking half still works -----------------------------------------
def test_a_click_on_a_sector_still_picks_it():
    """The press is held, so the pick has to come out of the RELEASE. If this
    fails the map is decorative."""
    owner, v, box = _map()
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    assert owner.picked == [], "the pick fired on the press, before the hand could move"
    _release(v, c.x(), c.y())
    assert owner.picked == [("conus", "CONUS")]


def test_a_hand_that_twitches_is_still_clicking():
    """A mouse under a real hand is never perfectly still."""
    owner, v, box = _map()
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    _move(v, c.x() + 2, c.y() + 1)
    _release(v, c.x() + 2, c.y() + 1)
    assert owner.picked == [("conus", "CONUS")]


def test_a_region_tile_opens_on_a_click_not_a_drag():
    owner, v, _box = _map(with_region=True)
    tile = [i for i in v.scene().items() if isinstance(i, RegionBoxItem)][0]
    c = _box_center(v, tile)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    assert owner.regions == ["Atlantic"]


def test_the_smallest_box_of_a_stack_wins_the_click():
    """COD's rule, and the same order the right-click menu offers: the boxes
    overlap heavily and the one on top is the one you were aiming at."""
    owner, v, big = _map()
    small = SectorBoxItem("fl", "Florida", [-88, -80, 24, 31],
                          QRectF(60, 60, 30, 20), owner)
    small.setZValue(big.zValue() + 1)
    v.scene().addItem(small)
    app.processEvents()
    c = _box_center(v, small)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    assert owner.picked == [("fl", "Florida")]


# --- the panning half ------------------------------------------------------
def test_dragging_the_map_pans_it_and_does_not_pick():
    """The whole request. A drag that starts on a sector must move the map,
    not select the sector it started over."""
    owner, v, box = _map()
    _wheel(v, up=True, n=4)
    before = v.mapToScene(v.viewport().rect().center())
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    for step in range(1, 6):
        _move(v, c.x() - 12 * step, c.y())
    _release(v, c.x() - 60, c.y())
    assert owner.picked == [], "a drag picked the box it started on"
    assert v.mapToScene(v.viewport().rect().center()) != before, "the map did not move"


def test_the_first_step_of_a_drag_does_not_jump_the_map():
    """_pan_last is shared with the middle-drag. Seeded from wherever the last
    gesture left it, the first delta is an absolute cursor position and the
    map leaps clean off the pane."""
    owner, v, box = _map()
    _wheel(v, up=True, n=6)
    v.horizontalScrollBar().setValue(v.horizontalScrollBar().maximum() // 2)
    v.verticalScrollBar().setValue(v.verticalScrollBar().maximum() // 2)
    start = (v.horizontalScrollBar().value(), v.verticalScrollBar().value())
    _press(v, 300, 200)
    _move(v, 290, 200)                 # first move past the slop
    moved = abs(v.horizontalScrollBar().value() - start[0])
    _release(v, 290, 200)
    assert moved <= 40, f"the first drag step jumped {moved} px"


def test_a_drag_on_a_fitted_map_leaves_it_fitted():
    """At the fit the scroll range is exactly zero, so a drag slides nothing.
    Marking that view un-fitted anyway lights ⤢ Fit with nothing to undo and
    switches off the refit that showEvent and resizeEvent do while fitted."""
    _owner, v, _box = _map()
    assert v._fitted
    _press(v, 300, 200)
    for step in range(1, 5):
        _move(v, 300 - 20 * step, 200)
    _release(v, 220, 200)
    assert v._fitted, "a drag that moved nothing un-fitted the view"


def test_a_pan_does_not_leave_a_dwell_drill_armed():
    """The hover drill is armed by the cursor coming to rest on a box, and it
    was armed before the button went down -- no hover events reach the scene
    during a drag, so nothing disarms it on the way. Left standing, the map
    drills into whatever the hand finished over and throws the pan away."""
    owner, v, box = _map()
    _wheel(v, up=True, n=4)
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    for step in range(1, 5):
        _move(v, c.x() - 20 * step, c.y())
    _release(v, c.x() - 80, c.y())
    assert owner.cancelled == 1, "the drill stayed armed through a pan"


def test_a_click_leaves_the_drill_alone():
    owner, v, box = _map()
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    assert owner.cancelled == 0


def test_the_middle_button_still_pans():
    """Kept because it costs nothing and it is what anyone who learned this
    map already has in their hands."""
    _owner, v, _box = _map()
    _wheel(v, up=True, n=4)
    before = v.horizontalScrollBar().value()
    _press(v, 300, 200, button=Qt.MouseButton.MiddleButton)
    _move(v, 240, 200, button=Qt.MouseButton.MiddleButton)
    _release(v, 240, 200, button=Qt.MouseButton.MiddleButton)
    assert v.horizontalScrollBar().value() != before


# --- the reset -------------------------------------------------------------
def test_double_clicking_bare_ground_fits_the_map():
    _owner, v, _box = _map()
    _wheel(v, up=True, n=4)
    assert not v._fitted
    v.mouseDoubleClickEvent(QMouseEvent(
        QEvent.Type.MouseButtonDblClick, QPointF(560, 370), QPointF(560, 370),
        Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    assert v._fitted


def test_double_clicking_a_sector_keeps_the_zoom_and_picks_once():
    """A double-click on a box has already picked it on the first click.
    Throwing the zoom away underneath that pick would undo the framing it was
    picked FROM -- and forwarding the event would pick the box a second time,
    because QGraphicsItem's default double-click handler re-runs the press."""
    owner, v, box = _map()
    _wheel(v, up=True, n=4)
    c = _box_center(v, box)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    v.mouseDoubleClickEvent(QMouseEvent(
        QEvent.Type.MouseButtonDblClick, QPointF(c.x(), c.y()),
        QPointF(c.x(), c.y()), Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    assert not v._fitted, "the zoom was thrown away under a pick"
    assert owner.picked == [("conus", "CONUS")], owner.picked


# --- the bars are gone, the range is not -----------------------------------
def test_the_scroll_bars_are_hidden_but_still_do_the_bounding():
    """The user's actual complaint. The bars go away; the RANGE they express
    is what clamps the pan and what test_zoom_floor.py asserts on, so it has
    to survive them."""
    _owner, v, _box = _map()
    off = Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert v.horizontalScrollBarPolicy() == off
    assert v.verticalScrollBarPolicy() == off
    assert v.horizontalScrollBar().maximum() == 0        # fitted: nowhere to go
    _wheel(v, up=True, n=5)
    assert v.horizontalScrollBar().maximum() > 0         # zoomed: bounded by the picture


# --- and every target can be told it was clicked ---------------------------
def test_only_the_view_handles_a_press_and_every_target_answers_to_activate():
    """The capability contract, pinned from both ends.

    The view is the only thing that may see a mouse press, because it is the
    only thing that can tell a click from the start of a pan. An item class
    that kept its own mousePressEvent would fire a second pick the day
    anything forwarded one; an item class that never grew an activate() is
    simply unreachable -- which is exactly how the route, nearest-station,
    river-gauge and state maps would have gone silently dead, with no test
    saying so.
    """
    import inspect
    src = inspect.getsource(sector_map)
    assert src.count("def mousePressEvent") == 1, (
        "a scene item still handles a press of its own")
    assert "def mousePressEvent" in inspect.getsource(SectorMapView)

    for cls in (sector_map.SectorBoxItem, sector_map.RegionBoxItem,
                sector_map.StationDotItem, sector_map.MesoFootprintItem,
                sector_map._HoverCatcher):
        act = getattr(cls, "activate", None)
        assert callable(act), f"{cls.__name__} cannot be clicked"
        # It must take the scene position: the full-panel catchers are
        # nothing BUT the position, and one signature keeps _activate_at
        # from having to know which kind of target it is holding.
        params = list(inspect.signature(act).parameters)
        assert len(params) == 2, f"{cls.__name__}.activate{tuple(params)}"


def test_a_box_the_map_is_hiding_is_not_a_target():
    """These maps keep their sector boxes hidden until the cursor is over the
    map, and Qt does not hit-test a hidden item -- so a click lands on
    whatever is underneath, exactly as it did when the items handled their own
    presses. Pinned because _activate_at asks the scene, and a version that
    asked the item list directly would start picking boxes nobody can see.
    """
    owner, v, box = _map()
    c = _box_center(v, box)
    box.setVisible(False)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    assert owner.picked == [], "a hidden box was picked"
    box.setVisible(True)
    _press(v, c.x(), c.y())
    _release(v, c.x(), c.y())
    assert owner.picked == [("conus", "CONUS")]


def test_the_hint_teaches_the_gesture_that_exists():
    """Nine strings said 'middle-drag pans'. A map that teaches a gesture it
    no longer uses is worse than one that says nothing."""
    import inspect
    src = inspect.getsource(sector_map)
    assert "middle-drag pans" not in src
    assert "drag to pan" in sector_map._HINT
    assert "scroll to" in sector_map._HINT
    # _HINT rides the readout strip, whose width once pushed the panel's
    # minimum from 741 to 920 px; the replacement must not be longer.
    assert len(sector_map._HINT) <= 160, len(sector_map._HINT)
