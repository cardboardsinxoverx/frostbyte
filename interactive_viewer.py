#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte interactive viewer — one reusable PyQt6 window that pages through the
LIVE matplotlib figures a product run produced (never a pile of pop-ups).

Design
------
A product, when its "Interactive" toggle is on, is rendered IN-PROCESS (the same
trick the skew-T popup uses) and hands back a list of `Page` objects. Each Page
carries a live `matplotlib.figure.Figure` plus optional hover metadata. This
window shows them as pages you flip with ◀ ▶ (or a jump dropdown), each with the
standard matplotlib pan/zoom/save toolbar, and read-only hover tooltips wired to
the real data — so hovering a storm's forecast point shows its lat/lon/wind, and
hovering a contour field shows the value under the cursor.

The window is a singleton the GUI keeps and REUSES: a new interactive run calls
`show_pages(...)` again and the same window repopulates. Static PNGs are still
written by the product's own `savefig`; interactive mode only ADDS this window.

Contract each product implements
--------------------------------
    from interactive_viewer import Page
    def render_interactive(argv) -> list[Page]:
        ...                                   # build the figure(s) as usual
        fig.savefig(png_path, ...)            # STILL save the static PNG
        return [Page(fig, title="Spaghetti Tracks", panels=[
            {"ax": ax_map,
             "bodies": [ {"x": lon, "y": lat, "title": "09W GONZALO",
                          "lines": ["Tau 24h", "65 kt / 978 mb", "18.4N 129.7E"],
                          "color": "#00BFFF"}, ... ],          # discrete points
             "cursor": lambda xdata, ydata: f"{ydata:.1f}N {xdata:.1f}E"}])]  # optional field readout

`panels` is optional; a Page with no panels is still fully pan/zoom-able, it just
has no tooltips. Hit-testing is done in DISPLAY (pixel) space so it works for
cartopy GeoAxes, rectangular axes and polar axes alike.
"""

import os
import re
os.environ.setdefault("QT_API", "pyqt6")

import matplotlib.patheffects as pe
from matplotlib.backends.backend_qtagg import (FigureCanvasQTAgg,
                                               NavigationToolbar2QT)

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                             QPushButton, QComboBox, QStackedWidget, QSizePolicy,
                             QScrollArea, QColorDialog, QMessageBox)

# FrostByte tooltip palette (kept local so the viewer pulls in no heavy deps).
GLASS_ACCENT = "#00BFFF"
GLASS_FILL = "#222A35"
TEXT_OUTLINE = [pe.withStroke(linewidth=2.5, foreground="black"), pe.Normal()]


class Page:
    """One live figure to show in the viewer.

    fig    : a matplotlib Figure (already fully drawn).
    title  : short label for the nav bar / jump dropdown.
    panels : optional list of hover specs, one per interactive Axes:
             {"ax": Axes,
              "bodies": [{"x","y","title","lines":[...],"color"}...],  # data coords
              "cursor": callable(xdata, ydata) -> str | None}          # optional
    """
    __slots__ = ("fig", "title", "panels")

    def __init__(self, fig, title="", panels=None):
        self.fig = fig
        self.title = title or "Figure"
        self.panels = panels or []


def attach_hover_tooltips(fig, panels, hit_radius_px=28.0):
    """Read-only hover tooltips on a finished figure. Hovering near any registered
    body pops a tooltip; hovering empty space in a panel with a `cursor` shows a
    live readout. Backend-agnostic (binds to fig.canvas).

    Fast + robust:
      * BLITTING -- only the tooltip is redrawn, never the whole (slow cartopy)
        map, so hover stays snappy on heavy figures.
      * pixel positions of every body are CACHED per draw, so a mouse-move is just
        a cheap distance scan even with thousands of points (intensity chart).
      * hit-testing runs across ALL panels in pixel space, independent of which
        axes matplotlib reports -- so stacked/overlapping axes (map + colorbar +
        advisory panel) never block a hit.
    """
    panel_by_ax = {id(p["ax"]): p for p in panels if p.get("ax") is not None}
    anns = {}
    state = {"bg": None}

    def _ann(ax):
        a = anns.get(id(ax))
        if a is None:
            a = ax.annotate(
                "", xy=(0, 0), xytext=(14, 14), textcoords="offset points",
                fontsize=8.0, color="white", weight="bold", zorder=60,
                ha="left", va="bottom", visible=False, annotation_clip=False,
                animated=True,          # excluded from the base draw so blit works
                bbox=dict(boxstyle="round,pad=0.4", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, alpha=0.96))
            try:
                a.set_path_effects(TEXT_OUTLINE)
            except Exception:
                pass
            anns[id(ax)] = a
        return a

    def _recache(_evt=None):
        # Cache every body's pixel position and grab the clean background for blit.
        for p in panels:
            ax = p.get("ax")
            if ax is None:
                continue
            for b in p.get("bodies", []):
                try:
                    px, py = ax.transData.transform((b["x"], b["y"]))
                    b["_px"], b["_py"] = float(px), float(py)
                except Exception:
                    b["_px"] = None
        try:
            state["bg"] = fig.canvas.copy_from_bbox(fig.bbox)
        except Exception:
            state["bg"] = None

    fig.canvas.mpl_connect("draw_event", _recache)

    def _blit(active):
        canvas = fig.canvas
        bg = state["bg"]
        try:
            if bg is not None:
                canvas.restore_region(bg)
                if active is not None and active.get_visible():
                    active.axes.draw_artist(active)
                canvas.blit(fig.bbox)
            else:
                canvas.draw_idle()
        except Exception:
            try:
                canvas.draw_idle()
            except Exception:
                pass

    def _on_move(event):
        if event.x is None:
            return
        # Don't fight the toolbar: skip while a mouse button is held (pan/zoom).
        if getattr(event, "button", None) is not None:
            return
        for a in anns.values():
            a.set_visible(False)
        active = None

        best, best_d, best_ax = None, hit_radius_px, None
        for p in panel_by_ax.values():
            ax = p["ax"]
            for b in p.get("bodies", []):
                px = b.get("_px")
                py = b.get("_py")
                if px is None:
                    continue
                d = ((px - event.x) ** 2 + (py - event.y) ** 2) ** 0.5
                if d <= best_d:
                    best_d, best, best_ax = d, b, ax
        if best is not None:
            a = _ann(best_ax)
            a.xy = (best["x"], best["y"])
            a.set_text(best["title"] + "\n" + "\n".join(best.get("lines", [])))
            try:
                a.get_bbox_patch().set_edgecolor(best.get("color", GLASS_ACCENT))
            except Exception:
                pass
            a.set_visible(True)
            active = a
        else:
            # Empty space: offer the hovered panel's cursor readout, if any.
            ax = event.inaxes
            p = panel_by_ax.get(id(ax)) if ax is not None else None
            if p is not None and p.get("cursor") is not None and event.xdata is not None:
                try:
                    txt = p["cursor"](event.xdata, event.ydata)
                except Exception:
                    txt = None
                if txt:
                    a = _ann(ax)
                    a.xy = (event.xdata, event.ydata)
                    a.set_text(txt)
                    try:
                        a.get_bbox_patch().set_edgecolor(GLASS_ACCENT)
                    except Exception:
                        pass
                    a.set_visible(True)
                    active = a
        _blit(active)

    fig.canvas.mpl_connect("motion_notify_event", _on_move)
    return _on_move


class _FitWidthScroll(QScrollArea):
    """Shows the canvas at FULL window width while keeping the figure's NATIVE
    proportions -- scaled by DPI, not by inch-size, so point-sized titles/legends
    keep their ratio to the boxes they sit in and never overflow (the small-window
    "title runs out of the cyan box" bug). When a product is taller than the view
    (e.g. the cone + advisory panel), it SCROLLS VERTICALLY instead of being
    crammed. Wide/short products just center."""
    def __init__(self, canvas, fw, fh):
        super().__init__()
        self._canvas = canvas
        self._fw = fw if (fw and fw > 0) else 1.0
        self._fh = fh if (fh and fh > 0) else 1.0
        self.setWidget(canvas)
        self.setWidgetResizable(False)
        self.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setStyleSheet("background:#000000;")

    def wheelEvent(self, e):
        """Let the wheel reach the canvas when it is over a navigable map.

        The canvas sits inside this scroll area, so by default a wheel notch
        scrolls the VIEWPORT and the map never sees the event -- the zoom
        gesture would silently scroll instead. Swallow it here whenever the
        page has a navigable map; otherwise fall through so a tall product
        (the cone + advisory panel) still scrolls the way it always did."""
        if getattr(self, "_fb_navigable", False):
            e.accept()
            return
        super().wheelEvent(e)

    def resizeEvent(self, e):
        self._fit()
        super().resizeEvent(e)

    def _fit(self):
        vp = self.viewport()
        vw, vh = vp.width(), vp.height()
        if vw <= 0:
            return
        aspect = self._fw / self._fh
        w = vw
        h = int(round(w / aspect))
        if h > vh:                        # a vertical scrollbar will appear -> reserve it
            sb = self.verticalScrollBar().sizeHint().width() or 14
            w = max(vw - sb, 50)
            h = int(round(w / aspect))
        # Keep the figure's INCH size native (dpi does the scaling), so text/boxes
        # stay proportional at any window size.
        try:
            self._canvas.figure.set_dpi(max(20.0, w / self._fw))
        except Exception:
            pass
        self._canvas.setFixedSize(w, h)


def _iter_geoaxes(page):
    """Yield the cartopy GeoAxes on a page (those carry a `.projection` and
    `.get_extent`), so map pages can gain zoom-reveals-detail behavior."""
    out = []
    try:
        for ax in page.fig.axes:
            if hasattr(ax, "projection") and hasattr(ax, "get_extent"):
                out.append(ax)
    except Exception:
        pass
    return out


_TOWN_CACHE = {"recs": None}


def _add_towns(ax, x0, x1, y0, y1, max_rank=6, limit=40):
    """Drop Natural Earth populated places (cities/towns) that fall in the current
    view, brightest/most-important first, de-duplicated per axes."""
    import cartopy.crs as ccrs
    from cartopy.io import shapereader
    recs = _TOWN_CACHE["recs"]
    if recs is None:
        try:
            path = shapereader.natural_earth(resolution="10m", category="cultural",
                                             name="populated_places")
            recs = list(shapereader.Reader(path).records())
        except Exception:
            recs = []
        _TOWN_CACHE["recs"] = recs
    lo_min, lo_max = min(x0, x1), max(x0, x1)
    la_min, la_max = min(y0, y1), max(y0, y1)
    seen = getattr(ax, "_fb_towns_seen", None)
    if seen is None:
        seen = set()
        ax._fb_towns_seen = seen
    added = 0
    for rec in recs:
        if added >= limit:
            break
        try:
            attrs = rec.attributes
            rank = attrs.get("SCALERANK", attrs.get("scalerank", 10))
            if rank is None or rank > max_rank:
                continue
            lon, lat = rec.geometry.x, rec.geometry.y
            inside = False
            for shift in (0.0, -360.0, 360.0):
                if lo_min <= lon + shift <= lo_max and la_min <= lat <= la_max:
                    inside = True
                    break
            if not inside:
                continue
            name = attrs.get("NAME", attrs.get("name", "")) or ""
            key = (round(lon, 2), round(lat, 2), name)
            if key in seen:
                continue
            seen.add(key)
            ax.plot(lon, lat, marker="o", markersize=2.2, color="#DDE6F0",
                    markeredgecolor="black", markeredgewidth=0.4,
                    transform=ccrs.PlateCarree(), zorder=6.5)
            if name:
                ax.text(lon, lat, "  " + name, fontsize=6.5, color="#E6E9F0",
                        transform=ccrs.PlateCarree(), zorder=6.6,
                        path_effects=TEXT_OUTLINE, clip_on=True)
            added += 1
        except Exception:
            continue


_PROV_CACHE = {"recs": None}


def _add_provinces(ax, x0, x1, y0, y1, limit=40):
    """Label states / provinces / prefectures (Natural Earth admin-1) that fall in
    the current view -- so China's provinces, Japan's prefectures, Korea's
    provinces, etc. get names, the way cities already do. De-duplicated per axes."""
    import cartopy.crs as ccrs
    from cartopy.io import shapereader
    recs = _PROV_CACHE["recs"]
    if recs is None:
        try:
            path = shapereader.natural_earth(resolution="10m", category="cultural",
                                             name="admin_1_states_provinces")
            recs = list(shapereader.Reader(path).records())
        except Exception:
            recs = []
        _PROV_CACHE["recs"] = recs
    lo_min, lo_max = min(x0, x1), max(x0, x1)
    la_min, la_max = min(y0, y1), max(y0, y1)
    seen = getattr(ax, "_fb_prov_seen", None)
    if seen is None:
        seen = set()
        ax._fb_prov_seen = seen
    added = 0
    for rec in recs:
        if added >= limit:
            break
        try:
            attrs = rec.attributes
            name = attrs.get("name", attrs.get("NAME", "")) or ""
            if not name:
                continue
            pt = rec.geometry.representative_point()
            lon, lat = pt.x, pt.y
            inside = False
            for shift in (0.0, -360.0, 360.0):
                if lo_min <= lon + shift <= lo_max and la_min <= lat <= la_max:
                    inside = True
                    break
            if not inside:
                continue
            key = (round(lon, 1), round(lat, 1), name)
            if key in seen:
                continue
            seen.add(key)
            ax.text(lon, lat, name, fontsize=6.5, color="#C9B8E8", style="italic",
                    ha="center", va="center", transform=ccrs.PlateCarree(),
                    zorder=6.4, path_effects=TEXT_OUTLINE, clip_on=True)
            added += 1
        except Exception:
            continue


def enable_zoom_detail(ax):
    """Progressively reveal geography as you work a map. Zooming IN layers in
    state/province + country borders, then rivers. Towns are PAN-AWARE: whenever
    the view changes while zoomed in -- zooming OR panning to a new area -- the
    towns now on screen are filled in (de-duplicated), after a short debounce so a
    burst of dragging settles into one update. Generic for any cartopy GeoAxes and
    fully guarded, so it never breaks a page if cartopy data is unavailable."""
    import cartopy.crs as ccrs
    import cartopy.feature as cfeature
    state = {"features": 0}

    # Debounce timer: coalesce a burst of pan/zoom limit-changes into one town scan
    # of the settled view. Kept alive by stashing it on the axes.
    timer = QTimer()
    timer.setSingleShot(True)

    def _scan_towns():
        try:
            x0, x1, y0, y1 = ax.get_extent(crs=ccrs.PlateCarree())
        except Exception:
            return
        span = max(abs(x1 - x0), abs(y1 - y0))
        if span >= 14:                    # only once zoomed in past the town threshold
            return
        max_rank = 8 if span < 6 else 6
        limit = 120 if span < 6 else 60
        try:
            _add_towns(ax, x0, x1, y0, y1, max_rank=max_rank, limit=limit)
            _add_provinces(ax, x0, x1, y0, y1)     # state/province/prefecture names
            ax.figure.canvas.draw_idle()
        except Exception:
            pass

    timer.timeout.connect(_scan_towns)

    def _on_lim(_a=None):
        try:
            x0, x1, y0, y1 = ax.get_extent(crs=ccrs.PlateCarree())
        except Exception:
            return
        span = max(abs(x1 - x0), abs(y1 - y0))
        want = 0
        if span < 30:
            want = 1
        if span < 14:
            want = 2
        if span < 6:
            want = 3
        # Borders/states/rivers are whole-dataset features -> add once per level
        # as you zoom in (they clip themselves to the view automatically).
        if want > state["features"]:
            state["features"] = want
            try:
                if want >= 1:
                    ax.add_feature(cfeature.STATES.with_scale("10m"),
                                   edgecolor="#5A6B7A", linewidth=0.4, zorder=3.2)
                    ax.add_feature(cfeature.BORDERS.with_scale("10m"),
                                   edgecolor=GLASS_ACCENT, linewidth=0.5, zorder=3.25)
                if want >= 2:
                    ax.add_feature(cfeature.RIVERS.with_scale("10m"),
                                   edgecolor="#3A6C8C", linewidth=0.4, alpha=0.6, zorder=3.1)
                    # International + major roads (Natural Earth 10m 'roads').
                    ax.add_feature(cfeature.NaturalEarthFeature(
                        "cultural", "roads", "10m", edgecolor="#B98A5A",
                        facecolor="none"), linewidth=0.35, alpha=0.55, zorder=3.15)
                ax.figure.canvas.draw_idle()
            except Exception:
                pass
        # Towns: rescan (debounced) on ANY pan/zoom while zoomed in, so panning to a
        # new region reveals its towns too. _add_towns de-dups against what's drawn.
        if span < 14:
            timer.start(180)

    ax.callbacks.connect("xlim_changed", _on_lim)
    ax.callbacks.connect("ylim_changed", _on_lim)
    ax._fb_zoom_timer = timer             # keep the timer from being garbage-collected


class _PageWidget(QWidget):
    """One stack page: a live Figure canvas (aspect-locked) + nav toolbar + hover
    + zoom-reveals-detail on any map axes."""
    def __init__(self, page, parent=None, on_pick=None, on_readout=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self._page = page
        self.canvas = FigureCanvasQTAgg(page.fig)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)

        # TODO(evan): this is still the MINIMAL freehand sketch -- single
        # width, gone on the next chart refresh/prefetch swap, no undo.
        # Revisit for the thorough pass: persistence across redraws,
        # undo/redo, line width, and baking strokes into Save.
        self._draw_color = "#FF3B30"
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.addWidget(self.toolbar)
        bar.addStretch(1)
        self.draw_btn = QPushButton("Draw")
        self.draw_btn.setCheckable(True)
        self.draw_btn.setFixedWidth(56)
        self.draw_btn.toggled.connect(self._on_draw_toggled)
        bar.addWidget(self.draw_btn)
        self.color_btn = QPushButton()
        self.color_btn.setFixedWidth(28)
        self.color_btn.setToolTip("Sketch color")
        self.color_btn.clicked.connect(self._on_pick_color)
        self._paint_color_btn()
        bar.addWidget(self.color_btn)
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.setFixedWidth(56)
        self.clear_btn.clicked.connect(self._on_clear_drawing)
        bar.addWidget(self.clear_btn)
        v.addLayout(bar)
        try:
            fw = float(page.fig.get_figwidth())
            fh = float(page.fig.get_figheight())
        except Exception:
            fw = fh = 1.0
        self._box = _FitWidthScroll(self.canvas, fw, fh)
        v.addWidget(self._box, 1)
        # Keep the hover handler alive for the life of the page.
        self._hover_cid = None
        if page.panels:
            self._hover_cid = attach_hover_tooltips(page.fig, page.panels)
        # Zoom-reveals-more-detail, and the mouse gestures, for any cartopy
        # map axes on the page. Both hang off axes-limit changes, so they
        # cooperate: wheeling in moves the limits, which is what makes the
        # borders and town labels fill in.
        navigable = False
        for gax in _iter_geoaxes(page):
            try:
                enable_zoom_detail(gax)
            except Exception:
                pass
            try:
                enable_map_navigation(gax, on_pick=on_pick,
                                      on_readout=on_readout)
                navigable = True
            except Exception:
                pass
        self._box._fb_navigable = navigable
        self.canvas.draw_idle()

    def _on_draw_toggled(self, checked):
        for gax in _iter_geoaxes(self._page):
            set_draw_mode(gax, checked)

    def _on_pick_color(self):
        chosen = QColorDialog.getColor(QColor(self._draw_color), self,
                                       "Sketch color")
        if not chosen.isValid():
            return
        self._draw_color = chosen.name()
        self._paint_color_btn()
        for gax in _iter_geoaxes(self._page):
            set_draw_color(gax, self._draw_color)

    def _paint_color_btn(self):
        self.color_btn.setStyleSheet(
            f"background-color: {self._draw_color}; border: 1px solid #666;")

    def _on_clear_drawing(self):
        for gax in _iter_geoaxes(self._page):
            clear_drawing(gax)


# Public alias. fb_mapwin embeds the same page widget in its region tabs rather
# than growing a second copy of the canvas/toolbar/hover/zoom wiring -- there is
# exactly one right way to put a live Figure on screen in this app, and this is
# it. Kept as an alias so the class above stays where the viewer's own code
# expects it.
PageView = _PageWidget


class InteractiveViewer(QDialog):
    """The one reusable multi-page interactive window."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("FrostByte — Interactive Viewer")
        # Non-modal so the main app stays usable while this is open.
        self.setModal(False)
        # A QDialog asks the window manager for a dialog frame, and most of them
        # hang a close button on that and nothing else -- so a chart you wanted
        # full-screen could only be resized by dragging a corner, and could not
        # be parked on the taskbar at all.
        #
        # SET the flags, never OR them onto windowFlags(). Qt.Dialog is
        # Qt.Window | 0x2, so `windowFlags() | Qt.Window` leaves the Dialog bit
        # exactly where it was -- the window type is a FIELD under
        # WindowType_Mask, not a bag of bits you add to. The min/max hints did
        # arrive, but the window still announced itself to the WM as
        # _NET_WM_WINDOW_TYPE_DIALOG, and a window manager gives a dialog a
        # close button and ignores the rest. Assigning the type outright is
        # what every other FrostByte window does, and why they all got their
        # buttons while this one sat there with a lone X.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.resize(1200, 820)
        self._pages = []
        self._product = None           # output-tree folder for a keep
        self._run_title = ""           # what the run called itself

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        # --- Top nav strip: ◀  title (i/N)  [jump]  ▶ ---
        nav = QHBoxLayout()
        self.prev_btn = QPushButton("◀")
        self.prev_btn.setFixedWidth(40)
        self.prev_btn.clicked.connect(self._prev)
        nav.addWidget(self.prev_btn)

        self.title_label = QLabel("—")
        self.title_label.setStyleSheet("font-weight: bold; font-size: 13px;")
        nav.addWidget(self.title_label)

        self.counter_label = QLabel("0 / 0")
        self.counter_label.setStyleSheet("color: #9AA3B4;")
        nav.addWidget(self.counter_label)

        nav.addStretch(1)

        # KEEPING. A captured page is not a file anywhere: fb_figcapture
        # suppresses the engine's path-writes, so the Figure on screen IS the
        # only copy of this chart. The matplotlib toolbar's floppy can write
        # one, but it opens on the last matplotlib directory and knows nothing
        # about the output tree -- so a chart you spent a minute zooming and
        # annotating had no obvious way home. These two mean what Save means
        # everywhere else in the app: keep it in the output folder, one click,
        # no dialog.
        self.save_one_btn = QPushButton("💾 Keep this")
        self.save_one_btn.setFixedWidth(104)
        self.save_one_btn.setToolTip(
            "Keep the chart on screen — your zoom and any sketch on it "
            "included — in your output folder, beside this product's other "
            "charts. Saved as “…_view”, because this is the working view and "
            "not the printed deliverable: the banner plate, emblem and stamp "
            "are off in here.")
        self.save_one_btn.clicked.connect(self._save_one)
        nav.addWidget(self.save_one_btn)

        self.save_all_btn = QPushButton("💾 Keep all")
        self.save_all_btn.setFixedWidth(96)
        self.save_all_btn.setToolTip(
            "Keep every page of this run in your output folder, each as it "
            "currently stands on screen.")
        self.save_all_btn.clicked.connect(self._save_all)
        nav.addWidget(self.save_all_btn)
        # Nothing to save until a run hands over pages.
        self.save_one_btn.setEnabled(False)
        self.save_all_btn.setEnabled(False)

        self.jump = QComboBox()
        self.jump.setMinimumWidth(220)
        self.jump.currentIndexChanged.connect(self._on_jump)
        nav.addWidget(self.jump)

        self.next_btn = QPushButton("▶")
        self.next_btn.setFixedWidth(40)
        self.next_btn.clicked.connect(self._next)
        nav.addWidget(self.next_btn)
        root.addLayout(nav)

        self.stack = QStackedWidget()
        root.addWidget(self.stack, 1)

        # Keyboard: Left/Right arrows page through.
        self.prev_btn.setShortcut(Qt.Key.Key_Left)
        self.next_btn.setShortcut(Qt.Key.Key_Right)

    # ------------------------------------------------------------------
    def show_pages(self, pages, run_title="", product=None):
        """Replace the current pages with `pages` (a list of Page) and show. Safe
        to call repeatedly — the same window repopulates instead of spawning new
        ones. Must be called on the GUI thread.

        `product` is the output-tree folder a keep from this window lands in —
        the engine's script stem (`weather_maps`), which is what
        `fb_paths.output_dir()` resolves to when that script runs as __main__
        for real. It has to be passed IN: under capture the engine's own
        OUTPUT_DIR is repointed at the scratch, so by the time the figures get
        here the product folder they would have used is gone. Falls back to the
        run title's first word, which carries the same stem."""
        self._clear()
        self._product = product
        self._run_title = run_title or ""
        self._pages = list(pages or [])
        self.jump.blockSignals(True)
        self.jump.clear()
        for i, pg in enumerate(self._pages):
            w = _PageWidget(pg)
            self.stack.addWidget(w)
            self.jump.addItem(f"{i + 1}. {pg.title}")
        self.jump.blockSignals(False)

        if run_title:
            self.setWindowTitle(f"FrostByte — {run_title}")
        if self._pages:
            self._goto(0)
        self.showMaximized()              # fill the monitor
        self.raise_()
        self.activateWindow()

    def _clear(self):
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            try:
                w.canvas.close()      # release the Agg/Qt canvas
            except Exception:
                pass
            w.setParent(None)
            w.deleteLater()
        self._pages = []

    def _goto(self, i):
        if not self._pages:
            self.title_label.setText("—")
            self.counter_label.setText("0 / 0")
            self.save_one_btn.setEnabled(False)
            self.save_all_btn.setEnabled(False)
            return
        self.save_one_btn.setEnabled(True)
        self.save_all_btn.setEnabled(True)
        i = max(0, min(len(self._pages) - 1, i))
        self.stack.setCurrentIndex(i)
        self.title_label.setText(self._pages[i].title)
        self.counter_label.setText(f"{i + 1} / {len(self._pages)}")
        if self.jump.currentIndex() != i:
            self.jump.blockSignals(True)
            self.jump.setCurrentIndex(i)
            self.jump.blockSignals(False)
        one = len(self._pages) > 1
        self.prev_btn.setEnabled(one)
        self.next_btn.setEnabled(one)

    def _prev(self):
        self._goto(self.stack.currentIndex() - 1)

    def _next(self):
        self._goto(self.stack.currentIndex() + 1)

    def _on_jump(self, idx):
        if idx >= 0:
            self._goto(idx)

    # -- saving --------------------------------------------------------------
    # ONE CLICK, INTO THE OUTPUT TREE. No dialog: the whole point of a keep is
    # that you already know where it goes -- output/<product>/<YYYYMMDD>/, the
    # same folder the static run of this product writes into, so a kept view
    # sits with the charts it belongs to and the Folder button finds it. Saving
    # somewhere else is what the toolbar's floppy is for.
    #
    # What gets written is the figure AS IT STANDS: the axes carry the zoom, and
    # the freehand strokes are real Line2D artists on them, so savefig picks up
    # both without any special casing. That is the point -- what you save is
    # what you were looking at.
    def _product_slug(self):
        """The output-tree folder for a keep. The explicit `product` the GUI
        passed, else the first word of the run title ('weather_maps · wwaadv'),
        which is the same script stem. 'interactive' only if neither is there,
        so a keep never lands loose in the root of the tree.

        Off the STORED run title, never off windowTitle(): the window title
        carries the 'FrostByte — ' prefix and, for four seconds after a keep,
        the flash message too. Parsing it would put a keep somewhere different
        depending on how recently you last saved."""
        for cand in (self._product, self._run_title):
            stem = str(cand or "").split("·")[0].strip()
            stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("_")
            if stem:
                return stem
        return "interactive"

    def _keep_dir(self):
        """output/<product>/<YYYYMMDD>/, created on demand. fb_paths is read at
        call time so an output folder changed in Settings is honored."""
        import fb_paths
        return fb_paths.output_dir(self._product_slug())

    def _slug(self, i):
        """A filename for page `i` from its title, e.g. 'CONUS Advisories' ->
        'conus_advisories'. Titles come from the engine's own chart header, so
        they are the words the forecaster already knows the chart by."""
        try:
            title = self._pages[i].title or f"page{i + 1}"
        except Exception:
            title = f"page{i + 1}"
        stem = re.sub(r"[^A-Za-z0-9]+", "_", str(title)).strip("_").lower()
        return stem or f"page{i + 1}"

    def _dest_for(self, i, stamp):
        """Where page `i` is kept.

        `_view` is in the name on purpose. A viewer keep is NOT the printed
        deliverable: fb_figcapture renders these with fb_banner.LITE and
        fb_watermark.LITE on, so the chart carries no banner plate, emblem,
        stamp or byline -- and it may carry a freehand sketch that no product
        run would ever produce. Dropping that into the product folder under a
        name indistinguishable from the real thing is how a briefing goes out
        with a chart that cannot be sourced. One word in the filename settles
        it at a glance in a directory listing.

        The timestamp is wall clock, not a model run: successive keeps of the
        same chart while you annotate it are different artifacts, and silently
        overwriting the last one is the wrong answer."""
        base = f"{self._slug(i)}_view_{stamp}"
        d = self._keep_dir()
        dest = os.path.join(d, base + ".png")
        n = 2
        while os.path.exists(dest):          # two keeps inside one minute
            dest = os.path.join(d, f"{base}-{n}.png")
            n += 1
        return dest

    def _figure_at(self, i):
        w = self.stack.widget(i)
        return getattr(w, "canvas", None) and w.canvas.figure

    def _write(self, i, dest):
        """Rasterize page `i` to `dest`. Facecolor is taken from the figure so
        the dark chart background survives -- savefig otherwise defaults to
        white and hands back a chart nobody can read."""
        fig = self._figure_at(i)
        if fig is None:
            raise OSError("that page has no figure to save")
        fig.savefig(dest, dpi=150, facecolor=fig.get_facecolor(),
                    edgecolor="none")

    @staticmethod
    def _stamp():
        from datetime import datetime
        return datetime.now().strftime("%Y%m%d_%H%M")

    def _save_one(self):
        if not self._pages:
            return
        i = self.stack.currentIndex()
        try:
            dest = self._dest_for(i, self._stamp())
            self._write(i, dest)
        except Exception as e:
            QMessageBox.warning(self, "Could not save",
                                f"Could not write into your output folder:\n{e}")
            return
        self._flash(f"Kept {os.path.basename(dest)} in {os.path.dirname(dest)}")

    def _save_all(self):
        if not self._pages:
            return
        stamp = self._stamp()                # one stamp for the whole run
        done, failed, where = 0, None, ""
        for i in range(len(self._pages)):
            try:
                dest = self._dest_for(i, stamp)
                self._write(i, dest)
                where = os.path.dirname(dest)
                done += 1
            except Exception as e:
                failed = e
                break
        if failed is not None:
            QMessageBox.warning(
                self, "Could not save",
                f"Kept {done} of {len(self._pages)} before this stopped it:"
                f"\n{failed}")
            return
        self._flash(f"Kept {done} view(s) in {where}")

    def _flash(self, msg):
        """Say it on the window's own title bar for a few seconds. The viewer
        has no status bar and is often the only window you are looking at, so
        a keep that says nothing reads as a keep that did not happen."""
        # Rebuild the base rather than reading it back off the window: keep
        # twice inside four seconds and the second flash would otherwise take
        # the FIRST flash as its base and compound them, then restore to that.
        base = (f"FrostByte — {self._run_title}" if self._run_title
                else "FrostByte — Interactive Viewer")
        flashed = f"{base}   ·   💾 {msg}"
        self.setWindowTitle(flashed)

        def _restore():
            # Only if nothing else has renamed the window meanwhile: a new run
            # can call show_pages inside these four seconds, and restoring
            # blindly would put the PREVIOUS run's title back over it.
            if self.windowTitle() == flashed:
                self.setWindowTitle(base)

        QTimer.singleShot(4000, _restore)

    def closeEvent(self, ev):
        # Tear down canvases so a re-open starts clean; keep the object for reuse.
        self._clear()
        super().closeEvent(ev)


# ---------------------------------------------------------------------------
# Map navigation: wheel zoom, drag pan, click, readout, measure
# ---------------------------------------------------------------------------
# The matplotlib toolbar can already pan and zoom, but only in MODES -- press
# the magnifier, rubber-band a box, press it again to get out. That is fine for
# a figure you are dissecting and wrong for a map you are reading, where you
# want to lean on the wheel and shove the map around without ever thinking
# about which mode you are in. The Live Sky window settled this already; this
# is the same feel, on a matplotlib canvas instead of a hand-painted one.
#
# The gestures, and why they can coexist:
#
#   wheel            zoom about the CURSOR, not the center -- so the feature
#                    you are pointing at stays under the pointer
#   drag             pan
#   click            a press that travelled <= 4 px is a CLICK, not a tiny
#                    drag. That one rule is what lets click-for-data share the
#                    left button with drag-to-pan (borrowed from fb_live_sky)
#   shift + drag     measure: great-circle distance and bearing along the leg
#   move             live lat/lon + the field value under the cursor
#
# Zoom and pan work by moving the axes limits, which is exactly what
# enable_zoom_detail listens for -- so geography and town labels fill in as you
# work the map, with no extra wiring.
CLICK_SLOP_PX = 4.0          # a press that travels no further than this is a click
ZOOM_STEP = 1.25             # per wheel notch


def _lonlat_at(ax, event):
    """(lon, lat) under a mouse event on a cartopy GeoAxes, or None."""
    import cartopy.crs as ccrs
    if event.inaxes is not ax or event.xdata is None:
        return None
    try:
        lon, lat = ccrs.PlateCarree().transform_point(
            event.xdata, event.ydata, ax.projection)
    except Exception:
        return None
    if lon != lon or lat != lat:          # NaN off the projection's disc
        return None
    return lon, lat


def _value_at(ax, event):
    """The plotted field's value under the cursor, or None.

    Asks the artists themselves via get_cursor_data, topmost first. Images and
    pcolormesh answer; FILLED CONTOURS DO NOT -- matplotlib has no way to
    invert a contour set back to a value, and most of these products are
    contourf. So this returns None a lot, and the readout is written to degrade
    to lat/lon alone rather than to pretend."""
    best = None
    for art in ax.get_children():
        if not getattr(art, "get_visible", lambda: False)():
            continue
        getter = getattr(art, "get_cursor_data", None)
        if getter is None:
            continue
        try:
            val = getter(event)
        except Exception:
            continue
        if val is not None:
            best = val                    # later children draw on top
    try:
        return float(best) if best is not None else None
    except (TypeError, ValueError):
        return None


def _great_circle(lon1, lat1, lon2, lat2):
    """(kilometres, initial bearing degrees) between two lon/lat points."""
    import math
    R = 6371.0088
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    dp = p2 - p1
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    dist = 2 * R * math.asin(min(1.0, math.sqrt(a)))
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return dist, (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def _set_cursor(canvas, shape):
    """Set the mouse cursor if this canvas is a Qt one.

    enable_map_navigation is wired from the Qt page widget in normal use, but
    the same axes can be handed a plain Agg canvas -- a headless render, or a
    test -- and Agg has no setCursor. An unstyled cursor is not worth an
    exception on every mouse press."""
    setter = getattr(canvas, "setCursor", None)
    if setter is None:
        return
    try:
        setter(shape)
    except Exception:
        pass


def enable_map_navigation(ax, on_pick=None, on_readout=None):
    """Wire the gestures above onto one cartopy GeoAxes.

    `on_pick(lon, lat)` fires on a click that did not travel -- LEFT or RIGHT
    button; `on_readout(text)` gets a one-line status string as the cursor
    moves (and None when it leaves the axes). Both optional. Returns a dict of
    connection ids, kept on the axes so nothing is garbage-collected out from
    under the canvas.

    Fully guarded: a page whose axes cannot report a lon/lat simply gets no
    navigation rather than a traceback on every mouse move."""
    canvas = ax.figure.canvas
    state = {"drag": None, "press": None, "measure": None, "line": None,
             "label": None, "draw_mode": False, "draw_color": "#FF3B30",
             "stroke": None, "stroke_pts": None, "strokes": [],
             "context": None}

    def _limits():
        return list(ax.get_xlim()), list(ax.get_ylim())

    def _clear_measure():
        for key in ("line", "label"):
            art = state[key]
            if art is not None:
                try:
                    art.remove()
                except Exception:
                    pass
                state[key] = None

    def on_scroll(event):
        if event.inaxes is not ax or event.xdata is None:
            return
        # Anchor on the cursor: the point under the pointer must not move, so
        # each limit is pulled toward it by the zoom factor. Zooming about the
        # CENTER instead is the thing that makes a map feel like it is fighting
        # you when you are chasing a feature into a corner.
        factor = (1.0 / ZOOM_STEP) if event.button == "up" else ZOOM_STEP
        (x0, x1), (y0, y1) = _limits()
        cx, cy = event.xdata, event.ydata
        nx0, nx1 = cx + (x0 - cx) * factor, cx + (x1 - cx) * factor
        ny0, ny1 = cy + (y0 - cy) * factor, cy + (y1 - cy) * factor
        # THE WHEEL BOTTOMS OUT ON THE DRAWN FRAMING. Zooming out past it only
        # ever bought a smaller map adrift in a bigger pane: the product framed
        # this extent, and there is no more chart outside it to go and find.
        # In stays unbounded -- that is where the detail is.
        home = state.get("home")
        if factor > 1.0 and home:
            (hx0, hx1), (hy0, hy1) = home
            if (nx1 - nx0) >= (hx1 - hx0) or (ny1 - ny0) >= (hy1 - hy0):
                # Land ON the framing rather than a hair inside it, so
                # is_fitted() agrees and the Fit button grays back out.
                nx0, nx1, ny0, ny1 = hx0, hx1, hy0, hy1
        ax.set_xlim(nx0, nx1)
        ax.set_ylim(ny0, ny1)
        canvas.draw_idle()

    def on_press(event):
        if event.inaxes is not ax:
            return
        if event.button == 3:
            # The right button is the CONTEXT click and nothing else -- it
            # never pans, measures or sketches, so it stays available over a
            # map the left button is busy drawing on. Recorded here only so
            # the release can tell a click from a stray drag.
            state["context"] = (event.x, event.y)
            return
        if event.button != 1:
            return
        if state["draw_mode"]:
            # Freehand sketch takes the left button whole -- no click/measure
            # underneath it, so a forecaster circling a feature never
            # accidentally drags the map instead.
            state["stroke"] = ax.plot(
                [event.xdata], [event.ydata], color=state["draw_color"],
                lw=2.0, zorder=70, solid_capstyle="round",
                solid_joinstyle="round")[0]
            state["stroke_pts"] = ([event.xdata], [event.ydata])
            return
        state["press"] = (event.x, event.y)
        if event.key == "shift":
            state["measure"] = _lonlat_at(ax, event)
            state["drag"] = None
        else:
            state["measure"] = None
            state["drag"] = (event.xdata, event.ydata)
            _set_cursor(canvas, Qt.CursorShape.ClosedHandCursor)

    def on_motion(event):
        # --- freehand sketch ---
        if state["draw_mode"] and state["stroke"] is not None:
            if event.inaxes is not ax or event.xdata is None:
                return
            xs, ys = state["stroke_pts"]
            xs.append(event.xdata)
            ys.append(event.ydata)
            state["stroke"].set_data(xs, ys)
            canvas.draw_idle()
            return

        # --- measuring ---
        if state["measure"] is not None:
            here = _lonlat_at(ax, event)
            if here is None:
                return
            lon0, lat0 = state["measure"]
            km, brg = _great_circle(lon0, lat0, here[0], here[1])
            _clear_measure()
            import cartopy.crs as ccrs
            state["line"] = ax.plot(
                [lon0, here[0]], [lat0, here[1]], transform=ccrs.Geodetic(),
                color=GLASS_ACCENT, lw=1.8, zorder=60,
                path_effects=TEXT_OUTLINE)[0]
            state["label"] = ax.annotate(
                f"{km:,.0f} km · {km * 0.539957:,.0f} nm · {brg:03.0f}°",
                xy=(event.xdata, event.ydata), xycoords="data",
                xytext=(10, 10), textcoords="offset points",
                color="white", fontsize=9, zorder=61,
                bbox=dict(boxstyle="round,pad=0.3", fc=GLASS_FILL,
                          ec=GLASS_ACCENT, alpha=0.92))
            canvas.draw_idle()
            return

        # --- panning ---
        if state["drag"] is not None and event.xdata is not None:
            # Move the limits by how far the CURSOR moved in data space, so the
            # ground stays glued to the pointer.
            dx = state["drag"][0] - event.xdata
            dy = state["drag"][1] - event.ydata
            (x0, x1), (y0, y1) = _limits()
            ax.set_xlim(x0 + dx, x1 + dx)
            ax.set_ylim(y0 + dy, y1 + dy)
            canvas.draw_idle()
            return

        # --- readout ---
        if on_readout is None:
            return
        ll = _lonlat_at(ax, event)
        if ll is None:
            on_readout(None)
            return
        lon, lat = ll
        text = (f"{abs(lat):.2f}°{'N' if lat >= 0 else 'S'}  "
                f"{abs(lon):.2f}°{'E' if lon >= 0 else 'W'}")
        val = _value_at(ax, event)
        if val is not None:
            text += f"   ·   {val:,.1f}"
        on_readout(text)

    def on_release(event):
        if event.button == 3:
            press = state["context"]
            state["context"] = None
            if press is None or on_pick is None:
                return
            moved = ((event.x - press[0]) ** 2
                     + (event.y - press[1]) ** 2) ** 0.5
            if moved <= CLICK_SLOP_PX:
                ll = _lonlat_at(ax, event)
                if ll is not None:
                    on_pick(ll[0], ll[1])
            return
        if state["draw_mode"]:
            if state["stroke"] is not None:
                state["strokes"].append(state["stroke"])
            state["stroke"] = None
            state["stroke_pts"] = None
            return
        was_measuring = state["measure"] is not None
        press = state["press"]
        state["drag"] = state["press"] = state["measure"] = None
        _set_cursor(canvas, Qt.CursorShape.CrossCursor)
        if was_measuring:
            return                     # leave the leg on screen to read
        if press is None or event.button != 1:
            return
        moved = ((event.x - press[0]) ** 2 + (event.y - press[1]) ** 2) ** 0.5
        # A press that did not travel is a CLICK, not a very short drag. This
        # one rule is what lets click-for-data share the left button with
        # drag-to-pan without a modal toolbar button.
        if moved <= CLICK_SLOP_PX and on_pick is not None:
            ll = _lonlat_at(ax, event)
            if ll is not None:
                on_pick(ll[0], ll[1])

    def on_leave(_event):
        if on_readout is not None:
            on_readout(None)

    cids = {
        "scroll": canvas.mpl_connect("scroll_event", on_scroll),
        "press": canvas.mpl_connect("button_press_event", on_press),
        "motion": canvas.mpl_connect("motion_notify_event", on_motion),
        "release": canvas.mpl_connect("button_release_event", on_release),
        "leave": canvas.mpl_connect("axes_leave_event", on_leave),
    }
    # The extent the PRODUCT framed, captured before the user touches
    # anything. Fit restores this rather than matplotlib's Home, which walks a
    # navigation stack the wheel and drag never push onto.
    state["home"] = (tuple(ax.get_xlim()), tuple(ax.get_ylim()))
    ax._fb_nav = (cids, state)     # keep the closures alive with the axes
    _set_cursor(canvas, Qt.CursorShape.CrossCursor)
    return cids


def fit_map(ax):
    """Put a navigated map back to the extent the product framed it at.

    Not matplotlib's Home: that replays a navigation stack the toolbar
    maintains, and wheel-zoom and drag-pan never push onto it -- pressing Home
    after wheeling around does nothing at all. The framing is captured by
    enable_map_navigation before the user's first gesture, so this is the
    product's own choice of extent rather than wherever the toolbar last was.

    Returns True if it moved something, so a caller can gray its own button.
    """
    nav = getattr(ax, "_fb_nav", None)
    if not nav:
        return False
    home = nav[1].get("home")
    if not home:
        return False
    if (tuple(ax.get_xlim()), tuple(ax.get_ylim())) == home:
        return False
    ax.set_xlim(*home[0])
    ax.set_ylim(*home[1])
    ax.figure.canvas.draw_idle()
    return True


def set_draw_mode(ax, on):
    """Toggle freehand sketching on a navigated GeoAxes.

    MINIMAL VERSION -- see TODO at _PageWidget's Draw/Clear buttons for what's
    still missing (persistence, undo, color/width choice).

    While on, left-drag sketches a line instead of panning the map; wheel-zoom
    and shift-drag-measure are unaffected. No-op on an axes that never got
    enable_map_navigation."""
    nav = getattr(ax, "_fb_nav", None)
    if not nav:
        return
    nav[1]["draw_mode"] = bool(on)


def set_draw_color(ax, color):
    """Set the color new freehand strokes are drawn in on `ax`.

    Only affects strokes drawn from here on -- existing ones keep the color
    they were drawn with, same as any other sketch tool. No-op on an axes
    that never got enable_map_navigation."""
    nav = getattr(ax, "_fb_nav", None)
    if not nav:
        return
    nav[1]["draw_color"] = color


def clear_drawing(ax):
    """Remove every freehand stroke drawn on `ax`. No-op if there are none."""
    nav = getattr(ax, "_fb_nav", None)
    if not nav:
        return
    state = nav[1]
    for art in state.get("strokes", []):
        try:
            art.remove()
        except Exception:
            pass
    state["strokes"] = []
    ax.figure.canvas.draw_idle()


def is_fitted(ax):
    """True when `ax` is still at the extent the product framed."""
    nav = getattr(ax, "_fb_nav", None)
    home = nav[1].get("home") if nav else None
    if not home:
        return True
    return (tuple(ax.get_xlim()), tuple(ax.get_ylim())) == home
