#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_tour.py — the first-launch tour: a spotlight walk around the window.

WHY
---
A first-time user lands on a spinning globe with eight tabs above it and no
idea that maps are made two clicks away, that finished ones land on Preview,
or that Ctrl+K finds anything in the catalog. The User Guide's Quick Start
card says all of that in print, on page 3 of a PDF nobody opens before
clicking around. This says it on the window itself, pointing at the real
controls, one at a time.

HOW
---
TourOverlay is a child widget laid over the whole launcher window. It dims
everything except one rounded spotlight around the control a step is about,
and hangs a card beside it: a title, a few sentences, Back / Next, and a way
out on every step (Esc, or the card's own button). Steps are data (STEPS,
below): each names its target by the launcher's own attribute or tab label,
plus an optional `enter` that puts the window on the right tab first.

A STEP NEVER FAILS THE TOUR. A target that is missing, hidden, or popped out
into a window of its own leaves that step's card centered with no spotlight;
the words still make sense without it. test_tour.py walks every step on a
stand-in window and pins that each target the steps name is still an
attribute the launcher assigns, so a rename shows up as a test failure
rather than as a tour that quietly stops pointing at things.

WHAT IT TOUCHES
---------------
Tab changes, and nothing else. The overlay eats every click and key that
lands on it, so a stray press during the tour cannot start a job. The one
exception is the last card's "Show me a surface map" button, which does what
Global Analysis's Chart in Products button does (arms the United States
surface analysis and puts the Charts page on it). It runs only on that
press, and only after the tour has closed.

WHEN IT RUNS
------------
Offered once, on a first launch (no settings.json existed when the window
was built), from the launcher's __main__ after the window is up. A test that
builds the window never sees it. The ? menu's "Take the tour" and the Guides
tab's card bring it back any time.

This module never imports frostbyte_gui: importing the launcher from inside
the running app loads a second copy of it. The host passes itself in.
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

from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import (QEasingCurve, QEvent, QRect, QRectF, Qt, QTimer,
                          QVariantAnimation, pyqtSignal)
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QLayout,
                             QPushButton, QVBoxLayout, QWidget)


# The launcher's brand tokens, for a host that passes none (the stand-in
# windows in the tests). The real launcher hands in its own C() values.
_PALETTE = {
    "surface_high": "#242835", "border": "#2C3242", "cyan": "#1FC4E8",
    "text": "#E6E9F0", "text_muted": "#9AA3B4", "text_faint": "#6B7385",
}

DIM = QColor(4, 8, 14, 172)   # the veil over everything but the spotlight
HOLE_PAD = 6                  # spotlight margin around its target
HOLE_R = 10.0                 # spotlight corner radius
GAP = 14                      # card to spotlight
EDGE = 16                     # card to the window's edge
CARD_W = 400
SLIDE_MS = 220                # the spotlight's move between steps
TRACK_MS = 400                # how often a step re-reads its target's place


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Step:
    key: str
    title: str
    body: str                                   # Qt rich text
    # host -> [(widget, QRect in that widget's coordinates, or None for the
    # whole widget), ...]. The spotlight is the union of the ones on screen.
    target: Optional[Callable] = None
    # host -> None: put the window where this step can be seen.
    enter: Optional[Callable] = None
    # (button label, host -> None, host -> bool available)
    action: Optional[tuple] = None


def attr(*names):
    """The host's widgets under these attribute names. A layout (the chip
    row is a FitRow) stands for the widget it lays out."""
    def find(host):
        out = []
        for n in names:
            w = getattr(host, n, None)
            if isinstance(w, QLayout):
                w = w.parentWidget()
            if isinstance(w, QWidget):
                out.append((w, None))
        return out
    return find


def first(*finders):
    """The first finder that has anything on screen."""
    def find(host):
        for f in finders:
            hits = [(w, r) for w, r in f(host) if _showing(w, host)]
            if hits:
                return hits
        return []
    return find


def both(*finders):
    def find(host):
        return [hit for f in finders for hit in f(host)]
    return find


def tab_strip(host):
    tabs = getattr(host, "tabs", None)
    return [(tabs.tabBar(), None)] if tabs is not None else []


def tab(*labels):
    """Buttons on the main tab strip, by label ("&&" is how Qt spells a
    literal ampersand on a tab; the launcher's _tab_name reads it back the
    same way)."""
    def find(host):
        tabs = getattr(host, "tabs", None)
        if tabs is None:
            return []
        bar = tabs.tabBar()
        return [(bar, bar.tabRect(i)) for i in range(tabs.count())
                if tabs.tabText(i).replace("&&", "&") in labels]
    return find


def go(name):
    """Enter a main tab through the launcher's own _goto_tab, which knows
    that "Regional Maps" means Mesoanalysis › Products."""
    def enter(host):
        f = getattr(host, "_goto_tab", None)
        if callable(f):
            f(name)
    return enter


def globe(host):
    f = getattr(host, "_goto_meso_browse", None)
    if callable(f):
        f()


def _first_map(host):
    """Global Analysis's Chart in Products, for the surface analysis over the
    whole United States: the row is armed and the Charts page goes to that
    region's Analysis side, where the chart is usually already built."""
    ok, msg = host._mapwin_in_products("mslp", "United States")
    flash = getattr(host, "_flash_status", None)
    if callable(flash) and msg:
        flash(msg if ok else f"Couldn't set that up: {msg}", 8)


def _first_map_ready(host):
    return (callable(getattr(host, "_mapwin_in_products", None))
            and getattr(host, "model_browser", None) is not None)


STEPS = [
    Step("welcome", "Welcome to FrostByte",
         "FrostByte makes weather maps on your own computer: analyses, model "
         "forecasts, satellite, radar, tropical and more, drawn from the same "
         "live data forecasters use.<br><br>"
         "This two-minute tour points out the few controls you need. "
         "<b>Esc</b> leaves at any time, and the <b>?</b> button at the top "
         "right brings the tour back."),
    Step("globe", "The globe: the weather right now",
         "FrostByte opens on a live analysis of the whole planet, which keeps "
         "itself up to date in the background.<br><br>"
         "Drag to spin it and scroll to zoom. Pick a field from the buttons "
         "down the left, such as surface pressure, jet-stream winds or "
         "instability, and the globe redraws in place. Right-click any spot "
         "for that point's menu.",
         target=first(attr("_meso"), attr("meso_subtabs")), enter=globe),
    Step("tabs", "Eight tabs",
         "The first four are where you choose what to make: <b>State "
         "Maps</b>, <b>Mesoanalysis</b>, <b>Satellite &amp; Radar</b> and "
         "<b>Specialty Plots</b> (tropical, aviation, space, climate, rivers, "
         "snow and more).<br><br>"
         "<b>Preview</b> shows what you've made. <b>Utilities</b> has text "
         "products and observations, <b>Guides</b> has reading guides and a "
         "weather course, and <b>Settings</b> holds your options.",
         target=tab_strip),
    Step("search", "Can't find something? Search for it",
         "Press <b>Ctrl+K</b> or click the search bar, then type what you're "
         "after in plain words, such as <i>radar</i>, <i>hurricane</i> or "
         "<i>500 mb</i>. Pick a result and FrostByte takes you to it with "
         "everything set.<br><br>"
         "The chips beside the search are one-click starting points. They "
         "set a product up but never run it, so nothing starts until you "
         "say so.",
         target=attr("_search_bar", "_chip_bar")),
    Step("charts", "Making maps: the Charts page",
         "This is <b>Mesoanalysis › Products</b>, where most maps are made. "
         "Choose <b>Analysis</b> (now) or <b>Forecast</b> at the top right, "
         "then a model, a region and a product down the left side.<br><br>"
         "Analysis charts build themselves in the background, so they're "
         "usually already there. On the Forecast side, the lit hours in the "
         "grid are ready to view: click one, or press play to loop them. "
         "<b>Generate this hour</b> makes a full-size copy of a forecast "
         "hour, and <b>Save this chart</b> keeps an analysis.",
         target=both(attr("_mb_mode_row"),
                     first(attr("model_browser"),
                           attr("_meso_products_page"))),
         enter=go("Regional Maps")),
    Step("jobs", "Jobs: what's running",
         "Everything you start becomes a job with its own progress bar in "
         "the <b>Jobs</b> panel at the bottom of the window, with an "
         "estimate of how long it usually takes. Keep working while it runs, "
         "or start several at once; the <b>×</b> on a job cancels it."
         "<br><br>This button (or <b>Ctrl+J</b>) shows and hides the panel.",
         target=attr("_jobs_toggle")),
    Step("preview", "Preview: what you made",
         "Finished maps land here, and this tab comes to the front by itself "
         "when a job you started is done. Use <b>‹</b> and <b>›</b> to page "
         "through them.<br><br>"
         "Nothing is filed until you press <b>Save this</b>. Maps you don't "
         "save are cleared out after three days, so your output folder only "
         "holds the ones you meant to keep.",
         target=both(tab("Preview"), attr("_preview_view")),
         enter=go("Preview")),
    Step("point", "The weather at one spot",
         "<b>Pick a point</b> opens a map you can click. Click anywhere for a "
         "plain-language briefing, a meteogram, an ensemble plume or the "
         "nearest river gauge. There's no need to make a map first.<br><br>"
         "Most finished maps work the same way: click a spot on one in "
         "Preview.",
         target=attr("locator_btn"), enter=globe),
    Step("settings", "Settings",
         "Three pages. <b>General</b> sets where your maps are saved and what "
         "happens after a run. <b>Keys &amp; AI</b> takes optional keys that "
         "unlock extras: EUMETSAT for Meteosat imagery over Europe and "
         "Africa, NASA for more microwave satellite passes, and an AI model "
         "for written briefings. <b>System</b> handles updates and "
         "diagnostics.<br><br>"
         "None of it is needed to start. Almost everything works with no "
         "account at all.",
         target=tab("Settings")),
    Step("help", "Help is always here",
         "The <b>?</b> button has the keyboard shortcuts (<b>F1</b>), the "
         "full User Guide (<b>F2</b>), FrostByte School (a free weather "
         "course) and the math behind every product. It also brings this "
         "tour back whenever you want it.",
         target=attr("_shortcuts_btn")),
    Step("first_map", "Make your first map",
         "A good first map is the surface analysis: pressure, highs and "
         "lows, and fronts across the United States right now. <b>Show me a "
         "surface map</b> takes you to it on the Charts page, where it's "
         "usually already drawn.<br><br>"
         "From there, try another product down the left, or switch to "
         "<b>Forecast</b> and click a lit hour.",
         action=("Show me a surface map", _first_map, _first_map_ready)),
]


def _showing(w, host):
    """On screen in the host's own window. A panel popped out into a window
    of its own is not; neither is anything on a tab that is not in front."""
    try:
        return w.isVisible() and w.window() is host.window()
    except RuntimeError:                   # the C++ half is already gone
        return False


# ---------------------------------------------------------------------------
# The overlay
# ---------------------------------------------------------------------------
class TourOverlay(QWidget):
    """The veil, the spotlight and the card, over the whole host window.

    `finished` carries how it ended: "done" (the last card's Finish or its
    action button) or "skipped" (Esc, Not now, Skip tour).
    """
    finished = pyqtSignal(str)

    def __init__(self, host, steps=None, palette=None):
        super().__init__(host)
        self._host = host
        self._steps = list(steps or STEPS)
        self._pal = dict(_PALETTE, **(palette or {}))
        self._i = -1
        self._hole = None          # QRectF on screen now (mid-slide, too)
        self._aim = None           # QRectF the current step wants
        self._closed = False
        self.setObjectName("TourOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)

        self._slide = QVariantAnimation(self)
        self._slide.setDuration(SLIDE_MS)
        self._slide.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._slide.valueChanged.connect(self._on_slide)

        self._build_card()

        self._track = QTimer(self)
        self._track.setInterval(TRACK_MS)
        self._track.timeout.connect(self._place)

        host.installEventFilter(self)
        self.setGeometry(host.rect())

    # -- the card ------------------------------------------------------------
    def _build_card(self):
        p = self._pal
        card = self._card = QFrame(self)
        card.setObjectName("TourCard")
        card.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        card.setStyleSheet(
            f"QFrame#TourCard {{ background:{p['surface_high']};"
            f"  border:1px solid {p['cyan']}; border-radius:10px; }}"
            f"QLabel {{ background:transparent; border:none; }}"
            f"QLabel#TourEyebrow {{ color:{p['cyan']}; font-size:11px;"
            f"  font-weight:bold; letter-spacing:1px; }}"
            f"QLabel#TourTitle {{ color:{p['text']}; font-size:17px;"
            f"  font-weight:bold; }}"
            f"QLabel#TourBody {{ color:{p['text_muted']}; font-size:13px; }}")
        card.setFixedWidth(CARD_W)
        v = QVBoxLayout(card)
        v.setContentsMargins(18, 14, 18, 14)
        v.setSpacing(8)
        self._eyebrow = QLabel()
        self._eyebrow.setObjectName("TourEyebrow")
        self._title = QLabel()
        self._title.setObjectName("TourTitle")
        self._title.setWordWrap(True)
        self._body = QLabel()
        self._body.setObjectName("TourBody")
        self._body.setWordWrap(True)
        self._body.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(self._eyebrow)
        v.addWidget(self._title)
        v.addWidget(self._body)
        v.addSpacing(4)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._skip_btn = self._button("Skip tour", "Ghost",
                                      lambda: self.close_tour("skipped"))
        self._back_btn = self._button("‹  Back", "Outline", self.back)
        self._act_btn = self._button("", "Outline", self._run_action)
        self._next_btn = self._button("Next  ›", "", self.next)
        row.addWidget(self._skip_btn)
        row.addStretch(1)
        row.addWidget(self._back_btn)
        row.addWidget(self._act_btn)
        row.addWidget(self._next_btn)
        v.addLayout(row)

    def _button(self, text, kind, fn):
        b = QPushButton(text, self._card)
        if kind:
            b.setObjectName(kind)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        # Keys stay with the overlay, whatever was last pressed.
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.clicked.connect(lambda _=False: fn())
        return b

    # -- walking -------------------------------------------------------------
    def start(self):
        self.show()
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._track.start()
        self.go_to(0)

    def next(self):
        if self._i >= len(self._steps) - 1:
            self.close_tour("done")
        else:
            self.go_to(self._i + 1)

    def back(self):
        if self._i > 0:
            self.go_to(self._i - 1)

    @property
    def index(self):
        return self._i

    @property
    def step(self):
        return self._steps[self._i] if 0 <= self._i < len(self._steps) else None

    def go_to(self, i):
        if self._closed:
            return
        self._i = max(0, min(i, len(self._steps) - 1))
        s = self._steps[self._i]
        if s.enter is not None:
            try:
                s.enter(self._host)
            except Exception:                   # noqa: BLE001 -- see docstring
                pass
        n = len(self._steps)
        last = self._i == n - 1
        self._eyebrow.setText("FIRST STEPS" if self._i == 0
                              else f"{self._i} OF {n - 1}")
        self._title.setText(s.title)
        self._body.setText(s.body)
        self._skip_btn.setText("Not now" if self._i == 0 else "Skip tour")
        self._skip_btn.setVisible(not last)
        self._back_btn.setVisible(self._i > 0)
        self._next_btn.setText("Show me around" if self._i == 0
                               else "Finish" if last else "Next  ›")
        ready = False
        if s.action is not None:
            label, _fn, avail = s.action
            try:
                ready = bool(avail(self._host))
            except Exception:                   # noqa: BLE001
                ready = False
            self._act_btn.setText(label)
        self._act_btn.setVisible(ready)
        # An action is the step's point, so it takes the accent and Finish
        # steps back to the neutral outline.
        self._act_btn.setObjectName("" if ready else "Outline")
        self._next_btn.setObjectName("Outline" if ready else "")
        for b in (self._act_btn, self._next_btn):
            b.style().unpolish(b)
            b.style().polish(b)
        self.raise_()
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._place(animate=True)
        # A tab that just came to the front lays itself out on the next pass
        # of the event loop, and a web page a little after that.
        QTimer.singleShot(0, self._place)
        QTimer.singleShot(150, self._place)

    def _run_action(self):
        s = self.step
        if s is None or s.action is None:
            return
        _label, fn, _avail = s.action
        host = self._host
        self.close_tour("done")
        try:
            fn(host)
        except Exception as e:                  # noqa: BLE001
            flash = getattr(host, "_flash_status", None)
            if callable(flash):
                flash(f"Couldn't set that up: {e}", 8)

    def close_tour(self, how="skipped"):
        if self._closed:
            return
        self._closed = True
        self._track.stop()
        self._slide.stop()
        try:
            self._host.removeEventFilter(self)
        except RuntimeError:
            pass
        self.hide()
        self.finished.emit(how)
        self.deleteLater()

    # -- where things go -----------------------------------------------------
    def target_rect(self, step=None):
        """The spotlight for `step` in overlay coordinates, or None."""
        s = step or self.step
        if s is None or s.target is None:
            return None
        try:
            hits = s.target(self._host)
        except Exception:                       # noqa: BLE001
            return None
        box = QRect()
        for w, r in hits:
            if not _showing(w, self._host):
                continue
            r = QRect(r) if r is not None else w.rect()
            if r.isEmpty():
                continue
            box = box.united(QRect(w.mapTo(self._host, r.topLeft()), r.size()))
        if box.isEmpty():
            return None
        box = box.adjusted(-HOLE_PAD, -HOLE_PAD, HOLE_PAD, HOLE_PAD)
        box = box.intersected(self.rect().adjusted(2, 2, -2, -2))
        return QRectF(box) if not box.isEmpty() else None

    def card_rect(self):
        return self._card.geometry()

    def _place(self, animate=False):
        if self._closed or self._i < 0:
            return
        if self.geometry() != self._host.rect():
            self.setGeometry(self._host.rect())
        aim = self.target_rect()
        moved = (aim is None) != (self._aim is None) or (
            aim is not None and self._aim is not None
            and max(abs(aim.left() - self._aim.left()),
                    abs(aim.top() - self._aim.top()),
                    abs(aim.width() - self._aim.width()),
                    abs(aim.height() - self._aim.height())) > 1.5)
        if moved:
            self._aim = aim
            if animate and aim is not None and self._hole is not None:
                self._slide.stop()
                self._slide.setStartValue(self._hole)
                self._slide.setEndValue(aim)
                self._slide.start()
            else:
                self._slide.stop()
                self._hole = aim
                self.update()
        self._place_card(aim)

    def _on_slide(self, value):
        self._hole = value
        self.update()

    def _place_card(self, hole):
        card = self._card
        card.layout().activate()
        h = card.heightForWidth(CARD_W)
        if h <= 0:
            h = card.sizeHint().height()
        W, H = self.width(), self.height()
        if hole is None:
            x, y = (W - CARD_W) // 2, (H - h) // 2
        else:
            hr = hole.toAlignedRect()
            cx = hr.center().x() - CARD_W // 2
            cy = hr.center().y() - h // 2
            spots = [
                (cx, hr.bottom() + GAP),                # below
                (cx, hr.top() - GAP - h),               # above
                (hr.right() + GAP, cy),                 # right
                (hr.left() - GAP - CARD_W, cy),         # left
            ]
            x = y = None
            for sx, sy in spots:
                sx = max(EDGE, min(sx, W - EDGE - CARD_W))
                sy = max(EDGE, min(sy, H - EDGE - h))
                if not QRect(sx, sy, CARD_W, h).intersects(hr):
                    x, y = sx, sy
                    break
            if x is None:
                # The spotlight fills the window (a whole page): the card goes
                # inside it, top right, clear of the sidebars pages keep on
                # their left.
                x = max(EDGE, min(hr.right() - GAP - CARD_W, W - EDGE - CARD_W))
                y = max(EDGE, min(hr.top() + GAP + 40, H - EDGE - h))
        card.setGeometry(int(x), int(y), CARD_W, int(h))
        card.raise_()

    # -- painting ------------------------------------------------------------
    def paintEvent(self, _e):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        veil = QPainterPath()
        veil.setFillRule(Qt.FillRule.OddEvenFill)
        veil.addRect(QRectF(self.rect()))
        if self._hole is not None:
            veil.addRoundedRect(self._hole, HOLE_R, HOLE_R)
        p.fillPath(veil, DIM)
        if self._hole is not None:
            p.setPen(QPen(QColor(self._pal["cyan"]), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(self._hole, HOLE_R, HOLE_R)
        p.end()

    # -- input: all of it stops here ------------------------------------------
    def event(self, e):
        # Every key is the tour's while it has focus, including the window's
        # own shortcuts (Ctrl+K, Ctrl+1..9): a palette or a tab switch
        # opening under the veil would only be a mystery.
        if e.type() == QEvent.Type.ShortcutOverride:
            e.accept()
            return True
        return super().event(e)

    def keyPressEvent(self, e):
        k = e.key()
        if k == Qt.Key.Key_Escape:
            self.close_tour("skipped")
        elif k in (Qt.Key.Key_Right, Qt.Key.Key_Return, Qt.Key.Key_Enter,
                   Qt.Key.Key_Space, Qt.Key.Key_PageDown):
            self.next()
        elif k in (Qt.Key.Key_Left, Qt.Key.Key_Backspace, Qt.Key.Key_PageUp):
            self.back()
        e.accept()

    def mousePressEvent(self, e):
        e.accept()

    def mouseReleaseEvent(self, e):
        e.accept()

    def mouseDoubleClickEvent(self, e):
        e.accept()

    def wheelEvent(self, e):
        e.accept()

    def eventFilter(self, obj, e):
        if obj is self._host and e.type() in (QEvent.Type.Resize,
                                              QEvent.Type.WindowStateChange):
            QTimer.singleShot(0, self._place)
        return False


def start(host, steps=None, palette=None, on_finish=None):
    """Run the tour over `host`, or bring back the one already running.
    `on_finish(how)` gets "done" or "skipped"."""
    live = getattr(host, "_tour", None)
    if isinstance(live, TourOverlay) and not live._closed:
        live.raise_()
        live.setFocus(Qt.FocusReason.OtherFocusReason)
        return live
    tour = TourOverlay(host, steps=steps, palette=palette)
    host._tour = tour

    def _done(how):
        if getattr(host, "_tour", None) is tour:
            host._tour = None
        if on_finish is not None:
            on_finish(how)
    tour.finished.connect(_done)
    tour.start()
    return tour
