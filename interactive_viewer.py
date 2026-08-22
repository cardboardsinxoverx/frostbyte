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
os.environ.setdefault("QT_API", "pyqt6")

import matplotlib.patheffects as pe
from matplotlib.backends.backend_qtagg import (FigureCanvasQTAgg,
                                               NavigationToolbar2QT)

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (QDialog, QWidget, QVBoxLayout, QHBoxLayout, QLabel,
                             QPushButton, QComboBox, QStackedWidget, QSizePolicy,
                             QScrollArea)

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
    def __init__(self, page, parent=None):
        super().__init__(parent)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(2)
        self.canvas = FigureCanvasQTAgg(page.fig)
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        v.addWidget(self.toolbar)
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
        # Zoom-reveals-more-detail for any cartopy map axes on the page.
        for gax in _iter_geoaxes(page):
            try:
                enable_zoom_detail(gax)
            except Exception:
                pass
        self.canvas.draw_idle()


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
        # be parked on the taskbar at all. Ask for the two buttons explicitly.
        # Qt keeps Window/Close implicitly, but naming every flag is what makes
        # the request stick across platforms.
        self.setWindowFlags(self.windowFlags()
                            | Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.resize(1200, 820)
        self._pages = []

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
    def show_pages(self, pages, run_title=""):
        """Replace the current pages with `pages` (a list of Page) and show. Safe
        to call repeatedly — the same window repopulates instead of spawning new
        ones. Must be called on the GUI thread."""
        self._clear()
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
            return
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

    def closeEvent(self, ev):
        # Tear down canvases so a re-open starts clean; keep the object for reuse.
        self._clear()
        super().closeEvent(ev)
