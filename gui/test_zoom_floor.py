"""The wheel bottoms out on the fitted view, and the view cannot drift off it.

Zooming out past fit only ever bought a smaller picture adrift in a bigger
pane. There is nothing outside itemsBoundingRect to go and look at — the
scene IS the map — so on a view whose whole job is the imagery, that is the
one direction with no payoff in it. In is another matter: the drape is
deliberately upscaled rather than refetched, so magnifying past the raster is
a real thing to want.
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
from PyQt6.QtCore import QPoint, QPointF, Qt
from PyQt6.QtGui import QWheelEvent
from PyQt6.QtWidgets import QApplication, QGraphicsScene

from sector_map import SectorMapView

app = QApplication.instance() or QApplication(["frostbyte-tests"])

_kept = []


def _view():
    scene = QGraphicsScene()
    scene.addRect(0, 0, 400, 300)
    v = SectorMapView(scene, owner=None)
    v.resize(600, 400)
    v.show()
    app.processEvents()
    v.fit_all()
    _kept.append((scene, v))
    return v


def _wheel(view, up):
    """One notch of the wheel over the middle of the viewport."""
    pos = QPointF(view.viewport().rect().center())
    ev = QWheelEvent(pos, view.mapToGlobal(pos.toPoint()).toPointF(),
                     QPoint(0, 0), QPoint(0, 120 if up else -120),
                     Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                     Qt.ScrollPhase.NoScrollPhase, False)
    view.wheelEvent(ev)
    app.processEvents()


def _scale(view):
    return view.transform().m11()


# --- the floor -------------------------------------------------------------
def test_the_wheel_will_not_go_below_fit():
    v = _view()
    at_fit = _scale(v)
    for _ in range(6):
        _wheel(v, up=False)
    assert _scale(v) == pytest.approx(at_fit, rel=0.03)


def test_a_view_already_at_fit_stays_fitted():
    """Which is what keeps ⤢ Fit grayed out — a button that silently does
    nothing reads as broken."""
    v = _view()
    assert v._fitted
    _wheel(v, up=False)
    assert v._fitted


def test_zooming_out_from_a_zoom_lands_on_the_fit_not_a_hair_above_it():
    v = _view()
    at_fit = _scale(v)
    for _ in range(3):
        _wheel(v, up=True)
    assert _scale(v) > at_fit and not v._fitted
    for _ in range(10):
        _wheel(v, up=False)
    assert v._fitted, "bottomed out near the fit without landing on it"
    assert _scale(v) == pytest.approx(at_fit, rel=0.03)


def test_the_floor_lands_on_the_fitted_framing_after_a_pan():
    """At the floor the SCALE would be right and the framing still off to one
    side, showing empty pane where the map used to be."""
    v = _view()
    for _ in range(3):
        _wheel(v, up=True)
    v.horizontalScrollBar().setValue(v.horizontalScrollBar().maximum())
    centred = v.mapToScene(v.viewport().rect().center())
    for _ in range(10):
        _wheel(v, up=False)
    assert v.mapToScene(v.viewport().rect().center()) != centred
    assert v._fitted


# --- in is still free ------------------------------------------------------
def test_zooming_in_is_unbounded():
    v = _view()
    at_fit = _scale(v)
    for _ in range(12):
        _wheel(v, up=True)
    assert _scale(v) > at_fit * 5
    assert not v._fitted


# --- the floor follows the scene ------------------------------------------
def test_the_floor_is_recomputed_not_remembered():
    """The scene is rebuilt under this view constantly — a bird switch, a
    region, a drill-in — and each rebuild changes what "the whole map" means.
    A cached floor would belong to a scene that is no longer on screen."""
    v = _view()
    was = v.fit_scale()
    v.scene().addRect(0, 0, 1600, 1200)          # a much bigger "whole map"
    app.processEvents()
    assert v.fit_scale() < was


# --- the scroll range is the picture, and nothing more ---------------------
# QGraphicsScene's implicit sceneRect only ever GROWS -- it is the union of
# everything the scene has ever held, and scene.clear() does not take it back.
# These scenes are rebuilt constantly at different extents, so the scroll range
# went on belonging to the biggest map of the session: at the FITTED view of a
# drilled-in meso you could still scroll 183 px, into the empty space where a
# CONUS frame used to be.
def test_a_fitted_view_cannot_scroll_at_all():
    """Nothing is off screen, so there is nowhere to go."""
    v = _view()
    assert v.verticalScrollBar().maximum() == 0
    assert v.horizontalScrollBar().maximum() == 0


def test_the_scroll_range_shrinks_with_the_scene():
    """The stale-sceneRect bug: a rebuild onto a SMALLER map used to leave the
    range sized for the bigger one it replaced."""
    v = _view()
    big = v.scene().sceneRect()
    v.scene().clear()
    v.scene().addRect(0, 0, 120, 90)          # a much smaller "whole map"
    v.fit_all()
    app.processEvents()
    assert v.scene().sceneRect().width() < big.width()
    assert v.verticalScrollBar().maximum() == 0
    assert v.horizontalScrollBar().maximum() == 0


def test_zoomed_in_you_can_pan_but_only_across_the_image():
    """The bars come back when there IS more picture than pane -- that is what
    they are for -- and they stop at its edges."""
    v = _view()
    for _ in range(5):
        _wheel(v, up=True)
    vb = v.verticalScrollBar()
    assert vb.maximum() > 0, "zoomed in with nothing to pan to"
    vb.setValue(vb.maximum())
    app.processEvents()
    # The bottom edge of the scene is the furthest the view may go.
    seen = v.mapToScene(v.viewport().rect()).boundingRect()
    assert seen.bottom() <= v.scene().sceneRect().bottom() + 1


def test_bottoming_out_puts_the_range_back_to_nothing():
    v = _view()
    for _ in range(5):
        _wheel(v, up=True)
    assert v.verticalScrollBar().maximum() > 0
    for _ in range(20):
        _wheel(v, up=False)
    assert v.verticalScrollBar().maximum() == 0
    assert v.horizontalScrollBar().maximum() == 0
