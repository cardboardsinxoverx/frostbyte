#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fb_codmodels.py — the model page, College of DuPage's shape.

WHAT THIS IS
------------
NEXLAB's forecast page (weather.cod.edu/forecast), for FrostByte's engines: a
row of models across the top, a rail down the left holding the run, the
parameters grouped by level, and the FORECAST HOURS as a grid of buttons; the
chart filling everything to the right, with a frame bar under it. Click an
hour, the chart changes. That is the whole interaction, and it is the one thing
the launcher could not do — a launcher answers "make me this", and reading a
model run is a hundred small asks of "now show me the next hour".

Evan, 2026-09-15, on a screenshot of NEXLAB: "it should look like this", and
then, circling the Products view's map half: "it has room for it here."

WHY IT OWNS NO STATE
--------------------
Every control here is a SECOND VIEW of a picker that already exists on the
Products card beside it — the model row drives `fcst_model`, the parameter rows
drive `fcst_map_group` / `fcst_map_type`, the hours come off `fcst_rng` and
`fcst_step`. Nothing is duplicated, because a duplicate is a thing that can
disagree: the fan rota builds what the CARD describes, so a viewer with its own
private model would be a viewer showing hours nothing was pre-building.

WHY IT IS FAST, WHICH IS THE WHOLE POINT
----------------------------------------
COD's slider is instant because every hour is already rendered on their
servers. Ours are too, when the fan rota has been through: a fan is a folder of
frames on disk, and this page is a viewer over exactly that folder. An hour
that is built is one pixmap load away; an hour that is not says so, in the
grid, before you click it — the lit squares ARE the loading bar COD draws over
its image, moved somewhere you can read it at a glance.

Nothing here renders. If the fan is missing, the button asks the rota for it
and the grid fills in behind you.
"""

import os

from PyQt6.QtCore import Qt, QTimer, pyqtSignal, QRectF
from PyQt6.QtGui import QPixmap, QPainter, QColor, QPen
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QComboBox,
                             QLabel, QPushButton, QScrollArea, QFrame,
                             QSizePolicy)

from fb_flow import FlowLayout

# The rail's width. COD's #navigation is a fixed 250px and their longest
# label is "SLP and Precipitation"; ours is "Cloud Ceiling & Flight Category",
# so the column is a little wider and the rows elide what still will not fit.
RAIL_W = 246

# The hour squares wrap to whatever width the strip under the chart has, so
# there is no per-row count to pick — only how wide one square is.
HOUR_W = 38

# The model row, grouped the way NEXLAB groups it — by how far the model runs,
# because that is the first thing you choose between. (heading, [model label]).
# Labels are the Products card's own, so a click here is a click there.
MODEL_GROUPS = (
    ("Short Range", ("HRRR", "NAM 3km")),
    ("Medium Range", ("NAM",)),
    ("Long Range", ("GFS", "ECMWF")),
    ("Blend", ("FrostByte Blend",)),
)


class RunCombo(QComboBox):
    """The run picker, which lists the model's posted cycles when you open it.

    NEXLAB's "Select Run" names a cycle and its completeness because the answer
    to "why does this look wrong" is often "you are reading the 06Z when the
    12Z is up". The Products card has had this control for a long time behind a
    ⟳ button; what it did not have is anyone pressing it, because a picker that
    reads "Latest" and nothing else does not look like it has a list in it.

    So the list is fetched when the popup OPENS, not on every model change: it
    is a subprocess and a NOMADS listing, and paying for that each time someone
    clicks a model would be a rota nobody asked for. Once per model per
    session, on the click that is actually asking to see the cycles."""

    def __init__(self, on_open, parent=None):
        super().__init__(parent)
        self._on_open = on_open

    def showPopup(self):
        try:
            self._on_open()
        except Exception:                                     # noqa: BLE001
            pass
        super().showPopup()


class HourBar(QWidget):
    """The sliding bar, College of DuPage's own: drag along the run.

    WHY NOT A QSlider. COD's bar is not a position indicator with a handle on
    it — the TRACK is the readout. It fills as the hours load, so at a glance
    you see how far into the run you can go before you have started dragging,
    and where the holes are. A QSlider's groove is one flat color and cannot
    say any of that without being re-skinned into this anyway.

    So it paints three things: every hour of the fan as a tick, the ones that
    are built filled, the ones the model does not post left as a hairline (see
    ModelBrowser._skip — asking GFS for F243 gets F252, for ever), and the hour
    on screen as a handle. Dragging snaps to the nearest BUILT hour, because
    landing on one that is not built would be asking the pane to show nothing.
    """

    picked = pyqtSignal(int)

    PAD = 10          # room for the handle at either end
    H = 22

    def __init__(self, parent=None):
        super().__init__(parent)
        self._hours = []
        self._built = set()
        self._skip = set()
        self._cur = None
        self.setFixedHeight(self.H)
        # NO MINIMUM. The bar is the one thing here that can be any width, so
        # it is the one thing that must not set a floor — see the flow row it
        # sits in.
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(False)

    def sizeHint(self):
        """Wide by preference, tiny by permission. A FlowLayout places on the
        HINT and wraps when a line will not take it, so this is what makes the
        bar a bar and not a stub — while the zero minimum above is what keeps
        it from setting a floor for the whole window."""
        from PyQt6.QtCore import QSize
        return QSize(620, self.H)

    def set_state(self, hours, built, skip, current):
        self._hours = list(hours or [])
        self._built = set(built or ())
        self._skip = set(skip or ())
        self._cur = current
        self.setToolTip(
            "Drag to run through the forecast. The filled part is what is "
            "already rendered; the hairlines are hours this model does not "
            "post." if self._hours else "")
        self.update()

    # -- geometry ------------------------------------------------------
    def _x(self, hour):
        if not self._hours:
            return self.PAD
        lo, hi = self._hours[0], self._hours[-1]
        span = max(1, hi - lo)
        usable = max(1, self.width() - 2 * self.PAD)
        return self.PAD + (hour - lo) / span * usable

    def _hour_at(self, x):
        """The nearest BUILT hour to a pixel position, or None."""
        if not self._built:
            return None
        return min(self._built, key=lambda h: abs(self._x(h) - x))

    # -- painting ------------------------------------------------------
    def paintEvent(self, _ev):
        if not self._hours:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        mid = h / 2.0
        # the track
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#1b2130"))
        p.drawRoundedRect(QRectF(self.PAD - 4, mid - 6,
                                 w - 2 * (self.PAD - 4), 12), 6, 6)
        # CONTIGUOUS RUNS, not a tick per hour. A fan fills from F000 forward
        # in pieces, so what the eye wants is one solid bar growing — a row of
        # separate ticks reads as a dotted line and says nothing about how far
        # it has got. Hours the model does not post do not break a run: they
        # were never coming, so leaving a gap there would show a hole that is
        # not one. They get a hairline of their own instead.
        step = max(1.0, (w - 2 * self.PAD) / max(1, len(self._hours)))
        p.setBrush(QColor("#2f8f5b"))
        run_lo = None
        prev = None
        for hh in self._hours:
            ok = hh in self._built or hh in self._skip
            if ok and run_lo is None:
                run_lo = hh
            if not ok and run_lo is not None:
                p.drawRect(QRectF(self._x(run_lo) - step / 2, mid - 5,
                                  max(1.0, self._x(prev) - self._x(run_lo)
                                      + step), 10))
                run_lo = None
            prev = hh
        if run_lo is not None:
            p.drawRect(QRectF(self._x(run_lo) - step / 2, mid - 5,
                              max(1.0, self._x(prev) - self._x(run_lo) + step),
                              10))
        # ...and the unpostable hours marked inside the run they sit in.
        p.setPen(QPen(QColor("#1b2130"), 1))
        for hh in self._skip:
            x = self._x(hh)
            p.drawLine(int(x), int(mid - 4), int(x), int(mid + 4))
        p.setPen(Qt.PenStyle.NoPen)
        # the hour on screen
        if self._cur is not None:
            x = self._x(self._cur)
            p.setBrush(QColor("#7aa2ff"))
            p.drawRoundedRect(QRectF(x - 3, mid - 9, 6, 18), 3, 3)
        p.end()

    # -- dragging ------------------------------------------------------
    def _seek(self, x):
        h = self._hour_at(x)
        if h is not None and h != self._cur:
            self._cur = h
            self.update()
            self.picked.emit(int(h))

    def mousePressEvent(self, ev):
        self._seek(ev.position().x())

    def mouseMoveEvent(self, ev):
        if ev.buttons() & Qt.MouseButton.LeftButton:
            self._seek(ev.position().x())


class ModelBrowser(QWidget):
    """The page. `owner` is the launcher window; every hook it reaches for is
    guarded, so a host without the Products card degrades to an empty page
    rather than failing to build."""

    def __init__(self, owner, parent=None):
        super().__init__(parent)
        self._owner = owner
        self._mode = "Forecast"      # Analysis | Forecast
        self._hour = None            # the forecast hour on screen
        self._skip = set()           # hours this model does not post
        self._frames = {}            # hour -> frame path, for the built fan
        self._playing = False
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._step_play)
        self._pix = None             # full-res source of what is on screen

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(4)
        self._models_bar = self._build_models()
        root.addWidget(self._models_bar)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        root.addLayout(body, 1)
        body.addWidget(self._build_rail())

        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        body.addLayout(right, 1)
        right.addWidget(self._build_stage(), 1)
        self._strip = self._build_framebar()
        right.addWidget(self._strip)

    # -- the model row ----------------------------------------------------
    def _build_models(self):
        bar = QFrame()
        bar.setObjectName("Inset")
        row = FlowLayout(bar, 6)
        row.setContentsMargins(8, 4, 8, 4)
        sp = bar.sizePolicy()
        sp.setHeightForWidth(True)
        sp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        bar.setSizePolicy(sp)
        self._model_btns = {}
        for heading, models in MODEL_GROUPS:
            lab = QLabel(heading)
            lab.setObjectName("Muted")
            row.addWidget(lab)
            for name in models:
                b = QPushButton(name)
                b.setObjectName("Param")
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda _c=False, n=name: self._pick_model(n))
                row.addWidget(b)
                self._model_btns[name] = b
        return bar

    # -- the rail ---------------------------------------------------------
    def _build_rail(self):
        """Select Model / Select Run, the parameters by level, the hours.

        A QScrollArea named NexRail, which is not decoration: the app's QSS
        has a block scoped to that name that turns a column of buttons into
        NEXLAB's stacked menu — flat full-width rows split by hairlines,
        section labels as centred bands — in this suite's own palette. It was
        written for the Satellite & Radar rails; this is the third page to
        wear it, and it is the page it was copied from in the first place."""
        rail = QScrollArea()
        rail.setObjectName("NexRail")
        rail.setWidgetResizable(True)
        rail.setFixedWidth(RAIL_W)
        rail.setFrameShape(QFrame.Shape.NoFrame)
        rail.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        # CAPPED, for the reason fb_mapwin's rail is: setWidgetResizable sizes
        # this to the viewport OR to its own minimum, whichever is larger, and
        # with no horizontal scrollbar "larger" just means clipped. One long
        # product label would take the whole column with it and every row would
        # lose its tail at the same time.
        inner.setMaximumWidth(RAIL_W)
        col = QVBoxLayout(inner)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        rail.setWidget(inner)

        # The parameter wall, rebuilt whenever the region's catalogue changes.
        self._param_host = QWidget()
        self._param_col = QVBoxLayout(self._param_host)
        self._param_col.setContentsMargins(0, 0, 0, 0)
        self._param_col.setSpacing(0)
        col.addWidget(self._param_host)
        self._param_btns = {}

        col.addStretch(1)
        self._rail = rail

        wrap = QWidget()
        wrap.setFixedWidth(RAIL_W)
        v = QVBoxLayout(wrap)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        # PINNED ABOVE THE SCROLLER. The model and the run are the two things
        # that have to be true before a chart on this page means anything, and
        # scrolling the parameter wall to reach 500 mb took them off screen.
        # MODE and REGION, above everything. This rail is the ONLY place a
        # product is chosen now (Evan, 2026-09-15: "there's NO REASON for TWO
        # PLACES to select what product you want. COMBINE THE TWO"), so the
        # two questions the old launcher rows answered — which region, and
        # analysis or forecast — have to be answerable here.
        modes = QWidget()
        mh = QHBoxLayout(modes)
        mh.setContentsMargins(4, 4, 4, 2)
        mh.setSpacing(2)
        self.mode_btns = {}
        for name in ("Analysis", "Forecast"):
            b = QPushButton(name)
            b.setObjectName("Param")
            b.setCheckable(True)
            b.setChecked(name == "Forecast")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(lambda _c=False, n=name: self._pick_mode(n))
            mh.addWidget(b, 1)
            self.mode_btns[name] = b
        v.addWidget(modes)

        rrow = QWidget()
        rh = QHBoxLayout(rrow)
        rh.setContentsMargins(6, 2, 6, 4)
        rh.setSpacing(6)
        cap = QLabel("Region")
        cap.setObjectName("Muted")
        rh.addWidget(cap)
        self.region_cb = QComboBox()
        self.region_cb.setMinimumWidth(0)
        self.region_cb.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.region_cb.setMinimumContentsLength(6)
        self.region_cb.currentTextChanged.connect(
            lambda _t: self._pick_region())
        rh.addWidget(self.region_cb, 1)
        v.addWidget(rrow)

        self.model_lab = self._readout(v, "Select Model", "—")

        runw = QWidget()
        rh2 = QHBoxLayout(runw)
        rh2.setContentsMargins(6, 2, 6, 4)
        rh2.setSpacing(4)
        rcap = QLabel("Select Run")
        rcap.setObjectName("Muted")
        rh2.addWidget(rcap)
        self.run_cb = RunCombo(self._load_runs)
        self.run_cb.setMinimumWidth(0)
        self.run_cb.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.run_cb.setMinimumContentsLength(6)
        self.run_cb.setToolTip(
            "Which posted cycle to read. Open it and the model's cycles are "
            "listed — Latest lets each product pick the newest run its own "
            "feed carries.\n\n"
            "A cycle marked 'imagery/precip only' is up at NCEP but has not "
            "reached UCAR's feed yet, which lags about an hour: simulated "
            "radar/satellite, smoke and precip totals can draw it, upper-air "
            "and parcel charts cannot.\n\n"
            "Pinning a run is part of the recipe, so the fan rota builds THAT "
            "cycle's hours; forecast_maps takes --run, which is why this is "
            "CONUS only.")
        self._run_tip = self.run_cb.toolTip()
        self.run_cb.currentTextChanged.connect(self._pick_run)
        rh2.addWidget(self.run_cb, 1)
        self.run_btn = QPushButton("\u21bb")
        self.run_btn.setFixedWidth(26)
        self.run_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.run_btn.setToolTip("List this model's posted cycles again.")
        self.run_btn.clicked.connect(lambda: self._load_runs(force=True))
        rh2.addWidget(self.run_btn)
        v.addWidget(runw)
        self._fcst_only = [self.model_lab.parentWidget(), runw]
        v.addWidget(rail, 1)
        # ONE Generate, at the foot of the one picker.
        self.gen_btn = QPushButton("Generate")
        self.gen_btn.setObjectName("NexGo")
        self.gen_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.gen_btn.setToolTip(
            "Make this product as a file. It lands on the Preview tab, styled "
            "per the Saved look dropdown.")
        self.gen_btn.clicked.connect(self._generate)
        v.addWidget(self.gen_btn)
        # ...and NOTHING ELSE. The hours used to sit down here under a header,
        # the way COD's do. Theirs fit: a NAM run is 29 squares. A GFS run at a
        # 3-hour step is 129, which in a 246px column is twenty-two rows — it
        # took the whole rail, crushed the parameter wall to four visible
        # products, and left the page with two separate hour pickers, this one
        # and the transport under the chart. Evan, 2026-09-15: "this looks
        # goofy. they need to be combined." They are: see _build_framebar.
        return wrap

    def _elide(self, text):
        """A label that fits the column, with the whole of it on the tooltip.

        A QPushButton does not elide — it grows, and in a fixed rail with no
        horizontal scrollbar growing means every row in the column loses its
        tail at once. Better to cut the one that is too long, visibly, and say
        so on hover."""
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(self.font())
        return fm.elidedText(text, Qt.TextElideMode.ElideRight, RAIL_W - 26)

    @staticmethod
    def _readout(col, caption, value):
        """One "Select X   VALUE" line: the caption on the left, what is
        currently chosen on the right. COD's, and it earns its place — the
        model and the run are the two things you have to be sure of before a
        chart means anything."""
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(6)
        lab = QLabel(caption)
        lab.setObjectName("Muted")
        h.addWidget(lab)
        h.addStretch(1)
        val = QLabel(value)
        val.setStyleSheet("font-weight:bold;")
        val.setAlignment(Qt.AlignmentFlag.AlignRight
                         | Qt.AlignmentFlag.AlignVCenter)
        # A readout is a READOUT: it reports, it does not get to decide how
        # wide the rail is. Long values elide in place.
        val.setMinimumWidth(0)
        val.setMaximumWidth(RAIL_W - 90)
        h.addWidget(val)
        col.addWidget(w)
        return val

    # -- the chart and its bar --------------------------------------------
    def _build_stage(self):
        """The chart pane.

        A BROWSER PAGE when there is one to be had (fb_model_web): zoom into
        the part of the country you care about, pan, the position under the
        cursor, and an hour change with no decode hitch — College of DuPage's
        pane, over this suite's charts. Evan, 2026-09-16: "instead of
        displaying an image for the model outputs, I'd like to display them
        like how college of dupage does."

        The QLabel stays as the fallback and is not vestigial: an install
        without QtWebEngine is a real one, and a scaled pixmap is a degraded
        chart pane rather than no chart pane.

        The view is made ON FIRST NEED, not here. A QWebEngineView is a real
        browser process and a profile, and building one at construction
        aborted a test suite that makes windows by the dozen — the same rule
        fb_mapwin's globe pane states, for the same reason. So the container
        is built now and the view moves into it the first time there is a
        chart to show."""
        self.web = None
        self._page_path = None
        self._page_sig = None
        host = QWidget()
        v = QVBoxLayout(host)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        self._stage_host = v
        self.stage = QLabel("Pick a model and a parameter.")
        self.stage.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stage.setObjectName("Muted")
        # WRAPPED, and with no minimum of its own. A QLabel's minimum width is
        # its longest unbreakable line, so the "nothing is built yet" sentence
        # was asking for 586px — which, stacked with the rail and the strip,
        # pushed the WHOLE WINDOW's minimum past the width of a 1920 screen.
        # The window manager's answer to a window that cannot fit is to drop
        # the maximize button, which is how this surfaced.
        self.stage.setWordWrap(True)
        self.stage.setMinimumWidth(0)
        self.stage.setMinimumHeight(240)
        self.stage.setSizePolicy(QSizePolicy.Policy.Expanding,
                                 QSizePolicy.Policy.Expanding)
        v.addWidget(self.stage, 1)
        return host

    def _ensure_web(self):
        """The browser pane, made the first time a chart needs one. Returns
        it, or None where QtWebEngine is missing — and the QLabel underneath
        keeps working, which is a degraded chart pane rather than none."""
        if self.web is not None:
            return self.web
        if not getattr(self, "_shown", False):
            # NOT BEFORE THE PAGE IS ON SCREEN. The panel refreshes itself as
            # it is built, and a browser process started during construction
            # is one started for a window that may never be looked at.
            return None
        if os.environ.get("PYTEST_CURRENT_TEST"):
            # AND NOT INSIDE A TEST, which is a guard I would rather not need
            # and could not find a better place for. A QWebEngineProfile built
            # partway through a pytest session does not raise, it SIGABRTs —
            # so nothing here can degrade around it, and the suite dies at
            # whichever test first opens this page. Creating the profile
            # earlier only moves the abort earlier. The pixmap pane below is
            # a real fallback and is what the suite exercises; the browser
            # pane is proved by the offscreen render in
            # scratch/web_render.py, which is not a pytest process.
            return None
        make = getattr(self._owner, "_mapwin_web_view", None)
        if not callable(make):
            return None
        try:
            web = make()
        except Exception:                                     # noqa: BLE001
            return None
        if web is None:
            return None
        web.setMinimumWidth(0)
        web.setMinimumHeight(240)
        web.setSizePolicy(QSizePolicy.Policy.Expanding,
                          QSizePolicy.Policy.Expanding)
        # A page cannot be told an hour until it has finished loading —
        # FB_SHOW does not exist before then — so the hour is asked for again
        # in the load handler rather than fired into a page that is not up.
        sig = getattr(web, "loadFinished", None)
        if hasattr(sig, "connect"):
            sig.connect(lambda _ok: self._web_loaded())
        self._stage_host.addWidget(web, 1)
        self.stage.setVisible(False)
        self.web = web
        return web

    def _build_framebar(self):
        """THE HOUR STRIP: one control, under the chart, full width.

        It was two. A grid of hour squares lived in the rail and a transport
        lived down here, which is the same question asked twice in two places
        — and the grid, at a GFS run's 129 hours, ate the column the
        parameters needed. Combined, both problems go: the squares get the
        whole width of the page and wrap into a handful of rows, the rail gets
        its height back, and the hour you are on is named once.

        Reading down: the hour on screen, the product, what is built, the
        transport and the build; then every hour of the fan as a square you
        can click. A lit square is an hour already rendered — COD paints that
        as a loading bar over the image, which says how many are ready but
        never which."""
        bar = QFrame()
        bar.setObjectName("Inset")
        outer = QVBoxLayout(bar)
        outer.setContentsMargins(8, 4, 8, 5)
        outer.setSpacing(4)

        head = QWidget()
        row = FlowLayout(head, 8)
        row.setContentsMargins(0, 0, 0, 0)
        hsp = head.sizePolicy()
        hsp.setHeightForWidth(True)
        hsp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        head.setSizePolicy(hsp)
        outer.addWidget(head)
        self.hour_box = QLabel("---")
        self.hour_box.setObjectName("Param")
        self.hour_box.setFixedWidth(52)
        self.hour_box.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row.addWidget(self.hour_box)
        self.hour_head = QLabel("")
        self.hour_head.setStyleSheet("font-weight:bold;")
        row.addWidget(self.hour_head)
        self.extent = QLabel("")
        self.extent.setObjectName("Muted")
        row.addWidget(self.extent)

        # THE SLIDING BAR, on its own line under the readout and above the
        # squares — COD's shape, where the bar sweeps and the squares jump.
        # A FLOW row, like the one above it. A QHBoxLayout's minimum is the
        # sum of its children, and a bar plus five transport buttons plus the
        # build came to 470px of floor — which, stacked with the rail, is how
        # the WINDOW's minimum got past the width of a 1920 screen last time
        # and lost its maximize button. The bar itself asks for nothing.
        slidew = QWidget()
        slide = FlowLayout(slidew, 8)
        slide.setContentsMargins(0, 0, 0, 0)
        ssp = slidew.sizePolicy()
        ssp.setHeightForWidth(True)
        ssp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        slidew.setSizePolicy(ssp)
        outer.addWidget(slidew)
        self.bar = HourBar()
        self.bar.picked.connect(self.show_hour)
        slide.addWidget(self.bar)

        def _tb(glyph, tip, slot):
            b = QPushButton(glyph)
            b.setFixedWidth(34)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        # COD's own set, and distinct glyphs for step and jump: "next" was a
        # play triangle with a thin space after it, which is not a symbol.
        # The transport rides the SLIDER's line, the way COD's does: the two
        # are one control for walking the run, and the row above is what the
        # run is.
        def _tb2(glyph, tip, slot):
            b = QPushButton(glyph)
            b.setFixedWidth(34)
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(slot)
            slide.addWidget(b)
            return b

        _tb2("\u23ee", "First built hour.", lambda: self._end(False))
        _tb2("\u25c0\u25c0", "Previous built hour.", lambda: self._step(-1))
        self.play_btn = _tb2("\u25b6", "Play the built hours as a loop.",
                             self._play_toggle)
        _tb2("\u25b6\u25b6", "Next built hour.", lambda: self._step(+1))
        _tb2("\u23ed", "Last built hour.", lambda: self._end(True))
        self.build_btn = QPushButton("\u21bb Build the missing hours")
        self.build_btn.setObjectName("NexGo")
        self.build_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.build_btn.setToolTip(
            "Render every hour of this fan in the background, and light the "
            "squares as they land. \U0001f501 Pre-build on the card does this "
            "on its own for whatever the card is pointed at; this is the same "
            "build, asked for now.")
        self.build_btn.clicked.connect(self._build_fan)
        slide.addWidget(self.build_btn)

        # The squares WRAP, which is the whole reason they had to come out of
        # the rail: a fixed column has one width, and a fan has anywhere from
        # nine hours to a hundred and twenty-nine.
        self._hour_host = QWidget()
        self._hour_flow = FlowLayout(self._hour_host, 2)
        self._hour_flow.setContentsMargins(0, 0, 0, 0)
        sp = self._hour_host.sizePolicy()
        sp.setHeightForWidth(True)
        sp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
        self._hour_host.setSizePolicy(sp)
        outer.addWidget(self._hour_host)
        self._hour_btns = {}
        return bar

    # -- reading the card -------------------------------------------------
    def _spec(self):
        """The Products card's current fan recipe, or None. One source of
        truth, and it is the card — see the module docstring."""
        fn = getattr(self._owner, "_fcst_anim_spec", None)
        if not callable(fn):
            return None
        try:
            spec, _why = fn()
        except Exception:                                     # noqa: BLE001
            return None
        return spec

    def _hours(self):
        """The hours the grid shows: the fan's own, so a lit square is always
        a frame the viewer can actually put on screen."""
        try:
            from frostbyte_gui import anim_frame_labels
            spec = self._spec()
            if spec is None:
                return []
            labels = anim_frame_labels(spec["command"], spec["frames"])
            return [int(t[1:]) for t in labels if t.startswith("F")]
        except Exception:                                     # noqa: BLE001
            return []

    def _fan(self):
        spec = self._spec()
        look = getattr(self._owner, "_fan_lookup", None)
        if spec is None or not callable(look):
            return None
        return look(spec["key"])

    # -- painting ---------------------------------------------------------
    def refresh(self):
        """Re-read the state and repaint everything. Cheap enough to call on
        any change — the only filesystem work is one index read and a listdir
        of the fan folder."""
        owner = self._owner
        if self.region_cb.count() == 0:
            self.region_cb.blockSignals(True)
            for label, _spec in self._regions():
                self.region_cb.addItem(label)
            self.region_cb.setCurrentText("United States")
            self.region_cb.blockSignals(False)
        fcst = (self._mode == "Forecast")
        for w in getattr(self, "_fcst_only", ()):
            if w is not None:
                w.setVisible(fcst)
        self._models_bar.setVisible(fcst)
        self._strip.setVisible(fcst)
        model = getattr(owner, "fcst_model", None)
        model = model.currentText() if model is not None else "—"
        self.model_lab.setText(self._elide_to(self.model_lab, model))
        for name, b in self._model_btns.items():
            b.setChecked(name == model)
            b.setEnabled(getattr(owner, "fcst_model", None) is None
                         or owner.fcst_model.isEnabled())
        self._sync_runs()
        self._sync_params()
        if fcst:
            self._sync_hours()
            self._sync_stage()
        elif self._ensure_web() is not None:
            self._page_sig = None
            self._sync_web()
        else:
            self.stage.setPixmap(QPixmap())
            self._pix = None
            _g, t, _r = self._row()
            self.stage.setText(
                f"{t.currentText() if t is not None else ''}\n\n"
                "Analysis products are made, not browsed — press Generate and "
                "it lands on the Preview tab.\n"
                "The hour grid belongs to the Forecast side.")

    @staticmethod
    def _elide_to(widget, text):
        from PyQt6.QtGui import QFontMetrics
        return QFontMetrics(widget.font()).elidedText(
            text, Qt.TextElideMode.ElideRight, max(40, widget.maximumWidth()))

    def _sync_params(self):
        """The parameter wall for this mode and region, grouped with a band per
        group. Rebuilt rather than re-labelled: changing either changes which
        groups EXIST, and a stale band over the wrong products is worse than a
        rebuild nobody sees."""
        owner = self._owner
        _g, type_cb, _run = self._row()
        if type_cb is None:
            return
        want = [(g, tuple(items)) for g, items in self._catalog().items()]
        if want == getattr(self, "_param_shape", None):
            cur = type_cb.currentText()
            for label, b in self._param_btns.items():
                b.setChecked(label == cur)
                if label == cur:
                    self._rail.ensureWidgetVisible(b, 0, 40)
            return
        self._param_shape = want
        while self._param_col.count():
            it = self._param_col.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._param_btns = {}
        cur = type_cb.currentText()
        for group, items in want:
            band = QLabel(group)
            band.setProperty("nexband", True)
            self._param_col.addWidget(band)
            for label in items:
                b = QPushButton(self._elide(label))
                b.setToolTip(label)
                b.setCheckable(True)
                b.setChecked(label == cur)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(
                    lambda _c=False, g=group, n=label: self._pick_param(g, n))
                self._param_col.addWidget(b)
                self._param_btns[label] = b
                if label == cur:
                    QTimer.singleShot(
                        0, lambda w=b: self._rail.ensureWidgetVisible(w, 0, 40))

    def _sync_hours(self):
        """The hour grid, and the only place the rota becomes visible: a lit
        square is an hour already rendered, a dim one is an hour that is not.
        That is COD's loading bar, told hour by hour."""
        hours = self._hours()
        warm = self._fan()
        # EXACT, not zipped. The index is hour -> frame now, because the rota
        # builds a long fan in pieces and pairing a sorted filename list with
        # a wanted-hour list only works while they are the same length.
        self._frames = ({h: p for h, p in (warm or {}).get("hours", {}).items()
                         if h in set(hours)})
        # HOURS THIS MODEL DOES NOT POST. Ask GFS for F243 and it answers with
        # F252: past F240 the ladder is twelve-hourly, not three. Those squares
        # can never light, so they say so instead of sitting dim next to the
        # ones that are merely still rendering — and they come out of the
        # denominator, or the count could never reach its own total.
        self._skip = set((warm or {}).get("skip") or ()) & set(hours)
        owner = self._owner
        prod = getattr(owner, "fcst_map_type", None)
        self.hour_head.setText(prod.currentText() if prod is not None else "")
        if hours != getattr(self, "_hour_shape", None):
            self._hour_shape = list(hours)
            while self._hour_flow.count():
                it = self._hour_flow.takeAt(0)
                w = it.widget() if it is not None else None
                if w is not None:
                    w.setParent(None)
                    w.deleteLater()
            self._hour_btns = {}
            for h in hours:
                b = QPushButton(f"{h:03d}")
                b.setObjectName("Param")      # the wall style, not the rail's
                # The wall's 8px side padding is right for a product name and
                # wrong for a three-digit square.
                b.setStyleSheet("padding:2px 1px;")
                b.setFixedSize(HOUR_W, 21)
                b.setCheckable(True)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
                b.clicked.connect(lambda _c=False, hh=h: self.show_hour(hh))
                self._hour_flow.addWidget(b)
                self._hour_btns[h] = b
        for h, b in self._hour_btns.items():
            built = h in self._frames
            gone = h in self._skip
            b.setEnabled(built)
            b.setChecked(h == self._hour)
            if built:
                b.setToolTip(f"F{h:03d}")
            elif gone:
                b.setToolTip(f"F{h:03d} — this model does not post it. Past "
                             f"F240 the GFS ladder is 12-hourly.")
            else:
                b.setToolTip(f"F{h:03d} — not built yet. ↻ Build the missing "
                             f"hours renders them.")
        if self._hour not in self._frames:
            self._hour = next(iter(sorted(self._frames)), None)
        self.bar.set_state(hours, self._frames, self._skip, self._hour)
        n = len(self._frames)
        total = len(hours) - len(self._skip)
        gone = f"  ·  {len(self._skip)} not posted" if self._skip else ""
        self.extent.setText(
            f"0 of {total} hours built — press ↻"
            if not n else
            f"{n} of {total} hours built"
            + ("" if n >= total else "  ·  filling in") + gone)

    def _sync_stage(self):
        self.hour_box.setText(f"F{self._hour:03d}"
                              if self._hour is not None else "---")
        if self._ensure_web() is not None:
            self._sync_web()
            return
        path = self._frames.get(self._hour)
        if not path:
            self._pix = None
            self.stage.setPixmap(QPixmap())
            self.stage.setText(
                "No hour of this fan is built yet.\n\n"
                "↻ Build the missing hours renders them in the background, "
                "and the squares below light up as they land.")
            return
        pix = QPixmap(path)
        if pix.isNull():
            self.stage.setText(f"Could not read {os.path.basename(path)}")
            return
        self._pix = pix
        self.stage.setText("")
        self._fit()

    def _sync_web(self):
        """Re-emit the page when the FAN changed, and otherwise just tell the
        page which hour to show.

        The signature is what decides: re-emitting on every hour click would
        throw away the decoded frames that make stepping instant, which is the
        whole reason this is a page and not a pixmap."""
        import fb_model_web
        hours = sorted(self._frames)
        sig = (self._owner.fcst_map_type.currentText(),
               self.model_lab.text(), tuple(hours))
        if sig != self._page_sig:
            self._page_sig = sig
            out = os.path.join(self._scratch(), "model_viewer.html")
            path = fb_model_web.emit(
                out, [(h, self._frames[h]) for h in hours],
                product=self._owner.fcst_map_type.currentText(),
                model=self.model_lab.text(),
                region=self.region_cb.currentText(),
                empty=("No hour of this fan is built yet — \u21bb Build the "
                       "missing hours renders them in the background, and "
                       "the squares below light up as they land."))
            if path:
                from PyQt6.QtCore import QUrl
                self._page_path = path
                self.web.setUrl(QUrl.fromLocalFile(os.path.abspath(path)))
                # The page has to finish loading before it can be told an
                # hour; the load handler asks for whatever is current then.
                return
        if self._hour is not None:
            self._run_js(f"window.FB_SHOW && FB_SHOW({int(self._hour)});")

    def _web_loaded(self):
        """The page is up: put the hour it should be showing on it."""
        if self._hour is not None:
            self._run_js(f"window.FB_SHOW && FB_SHOW({int(self._hour)});")

    def _scratch(self):
        """Where the page is written. Beside the frames it points at, under
        the preview scratch, so the three-day sweep takes both together."""
        import frostbyte_gui as G
        d = os.path.join(G.PREVIEW_ROOT, "_model_page")
        os.makedirs(d, exist_ok=True)
        return d

    def _run_js(self, js):
        if self.web is None:
            return
        try:
            self.web.page().runJavaScript(js)
        except Exception:                                     # noqa: BLE001
            pass

    def _fit(self):
        if self.web is not None:
            self._run_js("window.FB_FIT && FB_FIT();")
            return
        if self._pix is None:
            return
        self.stage.setPixmap(self._pix.scaled(
            self.stage.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def showEvent(self, ev):
        """First sight of the page is when its browser pane is worth making.
        Same gate fb_mapwin puts on the globe, and the refresh here is what
        turns the placeholder QLabel into the real chart."""
        super().showEvent(ev)
        first = not getattr(self, "_shown", False)
        self._shown = True
        if first:
            self.refresh()

    def resizeEvent(self, ev):
        """Refit the chart when the pane changes size.

        The page listens for its own resize and refits, and that is enough for
        a drag on the window edge — but it missed a MAXIMIZE, which arrives as
        one jump, and the chart stayed at the old scale pushed off to one side.
        The widget is the one that knows for certain it resized, so it says so.
        Debounced: a window drag is a hundred resize events and each one would
        be a round trip into the page."""
        super().resizeEvent(ev)
        if self.web is None:
            self._fit()
            return
        t = getattr(self, "_refit_timer", None)
        if t is None:
            t = self._refit_timer = QTimer(self)
            t.setSingleShot(True)
            t.timeout.connect(self._fit)
        t.start(120)

    # -- acting -----------------------------------------------------------
    # The regions this page offers, and what each one is called on the two
    # launcher rows underneath it. Read off the window's own table so there is
    # exactly one list of regions in the app.
    def _regions(self):
        table = getattr(self._owner, "_MAPWIN_REGION_ROW", None) or {}
        return [(label, spec) for label, spec in table.items()]

    def _region_spec(self):
        table = getattr(self._owner, "_MAPWIN_REGION_ROW", None) or {}
        return table.get(self.region_cb.currentText(), ("conus", "CONUS",
                                                        "CONUS"))

    def _aim(self):
        """Tell the rota that what is on screen just changed. A click is not
        a picker burst — it does not wait out the settle, and it outranks a
        piece still rendering for the product you just left."""
        fn = getattr(self._owner, "_fan_aim", None)
        if callable(fn):
            fn()

    def _pick_mode(self, name):
        self._mode = name
        for n, b in self.mode_btns.items():
            b.setChecked(n == name)
        self._param_shape = None          # the catalogue changes with the mode
        self.refresh()

    def _pick_region(self):
        """The region moved. Both rows underneath follow it, because which row
        Generate runs is decided by this one control now."""
        _key, _code, fcst = self._region_spec()
        cb = getattr(self._owner, "fcst_region", None)
        if cb is not None and cb.currentText() != fcst:
            cb.setCurrentText(fcst)
        self._param_shape = None
        self._aim()
        self.refresh()

    def _catalog(self):
        """The product menu for this mode and region — the launcher row's own,
        so the rail and the row can never offer different things."""
        owner = self._owner
        _key, code, fcst = self._region_spec()
        try:
            if self._mode == "Forecast":
                return owner._fcst_groups(fcst)
            return owner._meso_row_groups.get(_key) or {}
        except Exception:                                     # noqa: BLE001
            return {}

    def _row(self):
        """(group combo, product combo, handler) for the row this page is
        currently standing on."""
        owner = self._owner
        if self._mode == "Forecast":
            return (getattr(owner, "fcst_map_group", None),
                    getattr(owner, "fcst_map_type", None),
                    getattr(owner, "on_run_fcst", None))
        key, _code, _f = self._region_spec()
        spec = (getattr(owner, "_MESO_MENU_ROWS", {}) or {}).get(key)
        if not spec:
            return None, None, None
        return (getattr(owner, spec[0], None) if spec[0] else None,
                getattr(owner, spec[1], None),
                getattr(owner, spec[2], None))

    def _generate(self):
        """ONE Generate, running whichever row this page is standing on."""
        _g, _t, run = self._row()
        if callable(run):
            run()

    def _load_runs(self, force=False):
        """Ask the launcher to list this model's cycles, once per model unless
        ⟳ says otherwise. The owner does the work off the UI thread and fills
        its own combo; this page mirrors that combo when it lands."""
        owner = self._owner
        cb = getattr(owner, "fcst_run", None)
        if cb is None or not cb.isEnabled():
            return
        model = owner.fcst_model.currentText()
        if not force and getattr(self, "_runs_for", None) == model:
            return
        self._runs_for = model
        fn = getattr(owner, "on_refresh_runs", None)
        if callable(fn):
            fn()

    def _pick_run(self, text):
        """A cycle picked here is a cycle pinned on the card — and a different
        recipe, so the rota re-aims at it rather than going on filling the run
        you just left."""
        cb = getattr(self._owner, "fcst_run", None)
        if cb is None or not text or cb.currentText() == text:
            return
        i = cb.findText(text)
        if i < 0:
            return
        cb.setCurrentIndex(i)
        self._aim()
        self.refresh()

    def _sync_runs(self):
        """Mirror the card's run combo — its items and its pick. It is filled
        asynchronously (a subprocess listing NOMADS), so this is re-read on
        every refresh rather than wired to one signal."""
        cb = getattr(self._owner, "fcst_run", None)
        if cb is None:
            return
        want = [cb.itemText(i) for i in range(cb.count())]
        have = [self.run_cb.itemText(i) for i in range(self.run_cb.count())]
        self.run_cb.blockSignals(True)
        if want != have:
            self.run_cb.clear()
            self.run_cb.addItems(want)
        self.run_cb.setCurrentText(cb.currentText())
        self.run_cb.blockSignals(False)
        on = cb.isEnabled()
        self.run_cb.setEnabled(on)
        self.run_btn.setEnabled(on)
        # OCONUS and the whole planet read the latest cycle their own feed
        # has: forecast_maps owns --run and the adapters do not take it. The
        # full tooltip is kept rather than overwritten, or a trip through one
        # OCONUS region leaves CONUS wearing the OCONUS explanation for ever.
        self.run_cb.setToolTip(
            self._run_tip if on else
            "Cycles are a CONUS-engine choice — every other region reads the "
            "latest run its own feed carries.")

    def _pick_model(self, name):
        cb = getattr(self._owner, "fcst_model", None)
        if cb is not None and cb.isEnabled():
            cb.setCurrentText(name)
        self._runs_for = None        # a different model, a different cycle list
        self._aim()
        self.refresh()

    def _pick_param(self, group, label):
        """Picking here IS picking on the row underneath — that is what makes
        this the only place a product is chosen rather than a second one."""
        group_cb, type_cb, _run = self._row()
        try:
            if group_cb is not None:
                group_cb.setCurrentText(group)
            if type_cb is not None:
                type_cb.setCurrentText(label)
        except Exception:                                     # noqa: BLE001
            pass
        self._aim()
        self.refresh()

    def show_hour(self, h):
        self._stop()
        if h in self._frames:
            self._hour = h
        for hh, b in self._hour_btns.items():
            b.setChecked(hh == self._hour)
        self.bar.set_state(self._hour_shape or [], self._frames, self._skip,
                           self._hour)
        self._sync_stage()

    def _built(self):
        return sorted(self._frames)

    def _step(self, d):
        built = self._built()
        if not built:
            return
        if self._hour is None:
            self.show_hour(built[0])
            return
        ahead = [h for h in built if (h - self._hour) * d > 0]
        if ahead:
            self.show_hour(min(ahead) if d > 0 else max(ahead))

    def _end(self, last):
        built = self._built()
        if built:
            self.show_hour(built[-1] if last else built[0])

    def _play_toggle(self):
        if self._playing:
            self._stop()
            return
        if len(self._built()) < 2:
            return
        self._playing = True
        self.play_btn.setText("❙❙")
        self._timer.start(500)

    def _stop(self):
        if not self._playing:
            return
        self._playing = False
        self._timer.stop()
        self.play_btn.setText("▶")

    def _step_play(self):
        built = self._built()
        if len(built) < 2:
            self._stop()
            return
        i = (built.index(self._hour) + 1) % len(built) \
            if self._hour in built else 0
        self._hour = built[i]
        for hh, b in self._hour_btns.items():
            b.setChecked(hh == self._hour)
        self.bar.set_state(self._hour_shape or [], self._frames, self._skip,
                           self._hour)
        self._sync_stage()

    def _build_fan(self):
        """Ask the rota for this fan now. The same lane the background uses —
        one at a time, at background priority — so pressing this while it is
        already working is a no-op with a sentence rather than a second
        render of the same thing."""
        owner = self._owner
        spec = self._spec()
        if spec is None:
            return
        busy = getattr(owner, "_fan_spec", None)
        if getattr(owner, "_fan_proc", None) is not None:
            if busy and busy.get("key") == spec["key"]:
                self.extent.setText("already building — the squares light up "
                                    "as the hours land")
                return
            # A piece of some OTHER product is rendering. Pressing this is
            # asking for THIS one, so it takes the lane rather than being
            # told no about a chart that is not on screen.
            self._aim()
            self.extent.setText("starting on this product…")
            return
        build = getattr(owner, "_fan_build", None)
        if not callable(build):
            return
        build(spec)
        self.extent.setText(f"building {spec['frames']} hours in the "
                            f"background…")
