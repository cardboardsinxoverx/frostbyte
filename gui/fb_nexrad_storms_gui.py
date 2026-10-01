"""fb_nexrad_storms_gui.py -- the NEXRAD pane's storm cell table.

Beside the scan when the rail's Storms switch is on: one row per cell the
radar is tracking in the volume on screen (nexrad_storms.volume), sortable on
any column -- the numbers sort as numbers, and a blank sorts last -- and,
under it, when the picked cell reaches the towns in its path and the
reader's saved places (Location Watch points), from its NST motion.

The pane owns WHAT volume is up; this only shows it and says which cell the
reader picked (`on_select(cell id or None)`), so the map can ring it.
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
import html
import math
from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (QAbstractItemView, QCheckBox, QHBoxLayout,
                             QHeaderView, QLabel, QTableWidget,
                             QTableWidgetItem, QTextBrowser, QVBoxLayout,
                             QWidget)

import nexrad_storms as ns

_KEY = Qt.ItemDataRole.UserRole


class _Item(QTableWidgetItem):
    """A cell whose sort order is its number (UserRole), not its text. A
    blank ("—") sorts after every number whichever way the column runs:
    Qt sorts a descending column largest-first with this same comparison,
    so a blank is the largest value going up and the smallest going down."""

    def __lt__(self, other):
        a, b = self.data(_KEY), other.data(_KEY)
        if a is None or b is None:
            if a is None and b is None:
                return False
            tw = self.tableWidget()
            down = tw is not None and (
                tw.horizontalHeader().sortIndicatorOrder()
                == Qt.SortOrder.DescendingOrder)
            return (a is None) if down else (b is None)
        if isinstance(a, str) or isinstance(b, str):
            return str(a) < str(b)
        return a < b


class StormPanel(QWidget):
    """The cell table and the picked cell's arrivals."""

    COLUMN_TIPS = {
        "Cell": "The radar's storm cell ID (SCIT, from NST)",
        "dBZ max": "Highest reflectivity in the cell (NST)",
        "Hgt kft": "Height of that highest reflectivity, thousand ft (NST)",
        "Top kft": "Echo top over the cell, thousand ft (EET, the highest "
                   f"within {ns.TOP_RADIUS_KM:g} km of its centroid)",
        "POSH %": "Probability of severe hail (NHI) -- blank where the feed "
                  "has no hail index: it has carried none since 2022-05",
        "POH %": "Probability of any hail (NHI)",
        "Hail in": "Maximum expected hail size, inches (NHI)",
        "Meso": "Strongest mesocyclone (MDA) on the cell: its strength rank, "
                "L = low-level (NMD)",
        "TVS": "A tornado vortex signature goes with the cell: TVS = the "
               "radar's own (NMD's TVS column, or NTV where the feed has "
               "it); TVS FB = FrostByte's, off Level II velocity; rot FB = "
               "a deep rotation couplet short of TVS strength (FrostByte)",
        "Motion": "Where the cell moves FROM and how fast (NST)",
        "Az/Ran": "Azimuth and range from the radar",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.on_select = None
        self._body = None
        self._sel = None
        self._towns = None
        self.setMinimumWidth(300)
        self.setStyleSheet(
            "QWidget { background:#05080b; color:#e6f7ff; }"
            "QTableWidget { gridline-color:#1e2833; font-family:monospace;"
            " font-size:11px; selection-background-color:#6a1f5d; }"
            "QHeaderView::section { background:#10161d; color:#00BFFF;"
            " border:1px solid #1e2833; padding:2px 4px; font-size:11px; }"
            "QTextBrowser { border:1px solid #1e2833; font-size:11px; }")
        v = QVBoxLayout(self)
        v.setContentsMargins(4, 2, 2, 2)
        v.setSpacing(4)
        self._head = QLabel("Storm cells")
        self._head.setStyleSheet("color:#00BFFF; font-family:monospace;"
                                 "font-size:11px;")
        self._head.setWordWrap(True)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(6)
        top.addWidget(self._head, 1)
        # Follow the pick: while the loop plays, the panes keep the picked
        # cell's circulation centred at the zoom they are at.
        self.follow = QCheckBox("Follow")
        self.follow.setToolTip("Keep the picked cell centred as the loop "
                               "plays (at the zoom you are at; a fitted "
                               "pane has nothing to move)")
        self.follow.setStyleSheet("color:#e6f7ff; font-size:11px;")
        self.on_follow = None
        self.follow.toggled.connect(
            lambda on: self.on_follow(on) if self.on_follow else None)
        top.addWidget(self.follow, 0)
        # Swaths: the hour's rotation track and hail swath under the icons.
        self.swaths = QCheckBox("Swaths")
        self.swaths.setToolTip("The last hour's rotation track (40 kt+ "
                               "couplets on the lowest tilt, FrostByte's) "
                               "and hail swath (MESH ¾ in and up, where a "
                               "column product has been loaded), under the "
                               "icons")
        self.swaths.setStyleSheet("color:#e6f7ff; font-size:11px;")
        self.on_swaths = None
        self.swaths.toggled.connect(
            lambda on: self.on_swaths(on) if self.on_swaths else None)
        top.addWidget(self.swaths, 0)
        v.addLayout(top)
        self.table = QTableWidget(0, len(ns.TABLE_COLUMNS))
        self.table.setHorizontalHeaderLabels(ns.TABLE_COLUMNS)
        for k, name in enumerate(ns.TABLE_COLUMNS):
            self.table.horizontalHeaderItem(k).setToolTip(
                self.COLUMN_TIPS.get(name, ""))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.ResizeToContents)
        self.table.setSortingEnabled(True)
        # No column yet: re-enabling sorting after a fill sorts by the
        # indicator, and -1 is "leave the rows as they came".
        self.table.horizontalHeader().setSortIndicator(
            -1, Qt.SortOrder.AscendingOrder)
        # Until the reader clicks a header the rows stay in threat order
        # (TVS, meso rank, POSH, dBZ); after that, their sort holds.
        self._reader_sorted = False
        self.table.horizontalHeader().sectionClicked.connect(self._reader_sort)
        self.table.itemSelectionChanged.connect(self._picked)
        v.addWidget(self.table, 3)
        self._history = ()
        self.trends = CellTrends()
        v.addWidget(self.trends)
        self.arrivals = QTextBrowser()
        self.arrivals.setOpenLinks(False)
        v.addWidget(self.arrivals, 2)
        self._say_arrivals()

    # ---- what is up ----------------------------------------------------
    def volume(self):
        return self._body

    def selected(self):
        return self._sel

    def set_volume(self, body, note="", history=()):
        """Show volume json `body` (None: nothing for this scan), with the
        volumes before it (`history`, newest first) for the picked cell's
        trends. The pick and the sort survive a new volume: cell IDs
        carry across volumes, which is the point of them."""
        if body is self._body and not note:
            if history is not self._history:
                self._history = history
                self._say_trends()
            return
        self._body = body
        self._history = history
        t = self.table
        sort_col = t.horizontalHeader().sortIndicatorSection()
        sort_ord = t.horizontalHeader().sortIndicatorOrder()
        sorted_by_reader = self._reader_sorted and sort_col >= 0
        t.blockSignals(True)
        t.setSortingEnabled(False)
        cells = sorted((body or {}).get("cells") or (), key=ns.threat,
                       reverse=True)
        t.setRowCount(len(cells))
        keep = None
        for r, c in enumerate(cells):
            for k, (text, key) in enumerate(ns.cell_row(c)):
                it = _Item(text)
                it.setData(_KEY, key)
                if k > 0:
                    it.setTextAlignment(int(Qt.AlignmentFlag.AlignRight
                                            | Qt.AlignmentFlag.AlignVCenter))
                if c.get("tvs") or ns.fb_tvs(c):
                    it.setForeground(Qt.GlobalColor.red)
                t.setItem(r, k, it)
            if c["id"] == self._sel:
                keep = r
        t.setSortingEnabled(True)
        if sorted_by_reader:
            t.sortByColumn(sort_col, sort_ord)
        if keep is not None:
            for r in range(t.rowCount()):
                if t.item(r, 0).text() == self._sel:
                    t.selectRow(r)
        else:
            t.clearSelection()
            self._sel = None
        t.blockSignals(False)
        self._head.setText(self._head_text(body, note))
        self._say_arrivals()
        self._say_trends()

    def _say_trends(self):
        self.trends.set_trend(self._sel, ns.cell_trend(
            self._sel, self._body, self._history))

    def _reader_sort(self, _col):
        self._reader_sorted = True

    @staticmethod
    def _head_text(body, note):
        if not body:
            return note or "Storm cells — no storm-tracking volume for this scan"
        when = ""
        try:
            when = datetime.fromisoformat(body["valid"]).strftime("%H:%MZ")
        except (KeyError, TypeError, ValueError):
            pass
        n = len(body.get("cells") or ())
        src = " ".join(body.get("have") or ())
        return (f"Storm cells · {body.get('icao', '')} volume {when} · "
                f"{n} cell{'s' if n != 1 else ''} · from {src}"
                + (f" · {note}" if note else ""))

    # ---- the pick --------------------------------------------------------
    def select(self, cell_id):
        """Pick `cell_id` in the table (the map's hover asks this)."""
        t = self.table
        for r in range(t.rowCount()):
            if t.item(r, 0).text() == cell_id:
                t.selectRow(r)
                return True
        return False

    def _picked(self):
        rows = self.table.selectionModel().selectedRows() \
            if self.table.selectionModel() else []
        self._sel = self.table.item(rows[0].row(), 0).text() if rows else None
        self._say_arrivals()
        self._say_trends()
        if self.on_select is not None:
            self.on_select(self._sel)

    def _cell(self, cell_id):
        for c in (self._body or {}).get("cells") or ():
            if c["id"] == cell_id:
                return c
        return None

    def towns(self):
        if self._towns is None:
            try:
                import nexrad_overlay
                self._towns = nexrad_overlay.gazetteer() or False
            except Exception:                            # noqa: BLE001
                self._towns = False
        return self._towns or None

    def arrivals_html(self, cell_id, saved=None):
        """The picked cell's arrivals as the panel shows them. `saved`
        (name, lat, lon) defaults to the Location Watch points."""
        body = self._body or {}
        c = self._cell(cell_id)
        if c is None:
            return ("<i>Pick a cell to see when it reaches the towns in its "
                    "path and your saved places.</i>")
        lat, lon, valid = body.get("lat"), body.get("lon"), body.get("valid")
        head = f"<b>Cell {html.escape(c['id'])}</b>"
        mv = ns.motion_text(c)
        if ns.motion(c) is None:
            return (head + " — a new cell: the radar has no track for it "
                    "yet, so no arrival times.")
        head += f" — moving from {html.escape(mv)}"
        circ = ns.circulation(c, body)
        origin = circ[:2] if circ else None
        if circ:
            off = math.hypot(circ[0] - float(c["x"]), circ[1] - float(c["y"]))
            head += (f"<br>timed from {html.escape(ns.circulation_text(c, circ[2]))}"
                     + (f", {off:.0f} km off the cell's centroid"
                        if off >= 1.5 else ""))
        rot = c.get("rot")
        if rot:
            kind = ("TDS" if rot.get("tds")
                    else ("ETVS" if rot.get("etvs") else "TVS")
                    if ns.fb_tvs(c) else "rotation")
            head += (f"<br><span style='color:#ff5a5a'>FrostByte {kind}"
                     f"</span>: ΔV {rot.get('dv_kt')} kt, "
                     f"{rot.get('low_dv_kt')} kt at its base, "
                     f"{rot.get('tilts')} tilts")
            if rot.get("tds"):
                head += (" — <b>debris lofted</b> in the couplet"
                         + (f" (CC {rot['tds_cc']:.2f})"
                            if rot.get("tds_cc") is not None else "")
                         + ": a tornado on the ground")
        rows = [head]
        saved = ns.saved_places() if saved is None else saved
        if saved:
            got = ns.arrivals(c, lat, lon, [s[0] for s in saved],
                              [s[1] for s in saved], [s[2] for s in saved],
                              kinds=["saved"] * len(saved), valid=valid,
                              only_hits=False, origin=origin)
            named = {e["name"] for e in got}
            rows.append("<br><b>Your saved places</b>")
            for e in got:
                rows.append(f"&nbsp;&nbsp;{html.escape(e['name'])} — "
                            f"{html.escape(ns.eta_text(e))}")
            for name, _la, _lo in saved:
                if name not in named:
                    rows.append(f"&nbsp;&nbsp;{html.escape(name)} — not in "
                                "its path this hour")
        towns = ns.town_arrivals(c, lat, lon, self.towns(), valid=valid,
                                 origin=origin)
        rows.append(f"<br><b>Towns in its path</b> (next "
                    f"{ns.HORIZON_MIN:.0f} min, within "
                    f"{ns.CORRIDOR_KM:.0f} km of its track)")
        if towns:
            for e in towns:
                rows.append(f"&nbsp;&nbsp;{html.escape(e['name'])} — "
                            f"{html.escape(ns.eta_text(e))}")
        else:
            rows.append("&nbsp;&nbsp;none")
        return "<br>".join(rows)

    def _say_arrivals(self):
        self.arrivals.setHtml(self.arrivals_html(self._sel))


# --------------------------------------------------------------------------
# The key: what the pane's storm symbols are (Evan, 2026-09-30: "some kind
# of collapsable legend so I know what the difference is between that, the
# smaller yellow target, the pink target, etc"). Every symbol is drawn by
# the same code that draws it on the scan (fb_nexrad_view), so the key
# cannot drift from the pane. The strip's 🔑 shows and hides it; the ✕ in
# its corner hides it too.
# --------------------------------------------------------------------------
KEY_ROWS = (
    ("cell", "Storm cell (NST); its ID sits on its trailing side"),
    ("past", "Where it was, one dot a volume"),
    ("fcst", "Where NST expects it, 15-minute steps"),
    ("meso", "Mesocyclone (the radar's MDA), drawn to its radius"),
    ("meso_rank", "  thick = rank 5+ · ticks = low-level · dashed = elevated"),
    ("rot", "Rotation (FrostByte, off Level II): 40 kt+, 3 tilts deep"),
    ("tvs", "TVS (the radar's); hollow = elevated (ETVS)"),
    ("tvs_fb", "TVS (FrostByte, off Level II velocity)"),
    ("tds", "TDS (FrostByte): debris in the couplet, tornado on the ground"),
    ("trail", "Where its TVS has been this past hour"),
    ("swath_rot", "Rotation track: 40+ kt couplets this past hour"),
    ("swath_hail", "Hail swath: MESH ¾ in+ this hour (column product loaded)"),
    ("hail", "Hail: filled = severe likely (POSH 50%+), hollow = any"),
    ("pick", "The picked cell (click it, or its row in the table)"),
    ("zone_tvs", "Timing zone, the next hour by 15 min: a TVS storm"),
    ("zone_meso", "  … a mesocyclone or rotation held two volumes running"),
    ("zone_pick", "  … the picked cell"),
    ("zone_from", "  zones start at the circulation, else the centroid"),
    ("warn_to", "Tornado Warning"),
    ("warn_sv", "Severe Thunderstorm Warning"),
    ("warn_ff", "Flash Flood Warning"),
    ("sps", "Special Weather Statement (dashed)"),
)
# feeds/wwa_overlay: the tornado red, the severe-thunderstorm dark red,
# the flash-flood green, the statements' chartreuse.
_WARN_COLORS = {"warn_to": "#FF0000", "warn_sv": "#A50000",
                "warn_ff": "#2ecc71", "sps": "#7FFF00"}


def _key_pen(color, w, dash=None):
    pen = QPen(QColor(color), w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    if dash:
        pen.setDashPattern(list(dash))
    return pen


def draw_key_symbol(p, kind, c):
    """One row's symbol, centered on `c` (a QPointF) -- the scan's own
    drawing where there is one."""
    import fb_nexrad_view as nv
    p.setBrush(Qt.BrushStyle.NoBrush)
    x, y = c.x(), c.y()
    if kind == "cell":
        p.setPen(_key_pen(nv.STORM_TRACK, 1.2))
        p.drawEllipse(QPointF(x - 8, y), 4.0, 4.0)
        nv._halo_text(p, QPointF(x - 1, y + 4), "U9", "#ffffff", 8.0)
    elif kind == "past":
        p.setPen(_key_pen(nv.STORM_TRACK, 0.9))
        p.drawLine(QPointF(x - 11, y), QPointF(x + 11, y))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(QColor(nv.STORM_TRACK)))
        for dx in (-11, 0, 11):
            p.drawEllipse(QPointF(x + dx, y), 2.0, 2.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "fcst":
        p.setPen(_key_pen(nv.STORM_FCST, 1.0, (3.0, 2.0)))
        p.drawLine(QPointF(x - 11, y), QPointF(x + 11, y))
        p.setPen(_key_pen(nv.STORM_FCST, 1.1))
        for dx in (-8, 8):
            p.drawLine(QPointF(x + dx - 4, y), QPointF(x + dx + 4, y))
            p.drawLine(QPointF(x + dx, y - 4), QPointF(x + dx, y + 4))
    elif kind == "meso":
        r = 7.0
        p.setPen(_key_pen(nv.STORM_MESO, 2.2))
        p.drawEllipse(c, r, r)
        for k in range(4):
            a = math.radians(45 + 90 * k)
            p.drawLine(QPointF(x + r * math.cos(a), y + r * math.sin(a)),
                       QPointF(x + (r + 5) * math.cos(a),
                               y + (r + 5) * math.sin(a)))
    elif kind == "meso_rank":
        p.setPen(_key_pen(nv.STORM_MESO, 1.1, (3.0, 2.0)))
        p.drawEllipse(c, 7.0, 7.0)
    elif kind == "rot":
        nv._rot_icon(p, c, r=6.0)
    elif kind == "tvs":
        nv._tvs_icon(p, c, r=7.0)
    elif kind == "tvs_fb":
        nv._tvs_icon(p, c, fb=True, r=7.0)
    elif kind == "tds":
        nv._tvs_icon(p, c, fb=True, r=7.0, tds=True)
    elif kind in ("swath_rot", "swath_hail"):
        steps = nv.SHEAR_STEPS if kind == "swath_rot" else nv.HAIL_STEPS
        for k, (_s, color) in enumerate(reversed(steps)):
            col = QColor(color)
            col.setAlpha(170)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawRect(QRectF(x - 12 + 8 * k, y - 5, 7, 10))
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "trail":
        p.setPen(_key_pen("#000000dc", 3.6))
        p.drawLine(QPointF(x - 11, y), QPointF(x + 11, y))
        p.setPen(_key_pen(nv.STORM_TVS, 1.8))
        p.drawLine(QPointF(x - 11, y), QPointF(x + 11, y))
        p.setBrush(QBrush(QColor(nv.STORM_TVS)))
        p.setPen(_key_pen("#000000", 1.0))
        for dx in (-9, 0, 9):
            p.drawEllipse(QPointF(x + dx, y), 3.0, 3.0)
        p.setBrush(Qt.BrushStyle.NoBrush)
    elif kind == "hail":
        p.setPen(_key_pen(nv.STORM_HAIL, 1.2))
        p.setBrush(QBrush(QColor(nv.STORM_HAIL)))
        p.drawPath(nv._tri(QPointF(x - 6, y + 2), 6.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(nv._tri(QPointF(x + 8, y + 2), 6.0))
    elif kind == "pick":
        p.setPen(_key_pen(nv.STORM_PICK, 1.6))
        p.drawEllipse(c, 8.0, 8.0)
        p.setPen(_key_pen(nv.STORM_TRACK, 1.2))
        p.drawEllipse(c, 3.0, 3.0)
    elif kind.startswith("zone_"):
        color = nv.ZONE_COLORS.get(kind[5:], nv.STORM_FCST)
        if kind == "zone_from":
            p.setPen(_key_pen(nv.STORM_MESO, 1.4))
            p.drawEllipse(QPointF(x, y + 5), 3.5, 3.5)
            color = nv.STORM_MESO
        cone = QPainterPath(QPointF(x - 3, y + 8))
        cone.lineTo(QPointF(x - 10, y - 8))
        cone.lineTo(QPointF(x + 10, y - 8))
        cone.lineTo(QPointF(x + 3, y + 8))
        cone.closeSubpath()
        p.setPen(_key_pen("#000000c8", 3.4))
        p.drawPath(cone)
        p.setPen(_key_pen(color, 1.8))
        p.drawPath(cone)
        p.setPen(_key_pen(color, 1.0, (4.0, 2.5)))
        p.drawLine(QPointF(x - 6.5, y), QPointF(x + 6.5, y))
    elif kind in _WARN_COLORS:
        dash = (6.0, 3.0) if kind == "sps" else None
        p.setPen(_key_pen(_WARN_COLORS[kind], 2.0, dash))
        p.drawRect(QRectF(x - 11, y - 6, 22, 12))


class StormKey(QWidget):
    """The pane's key to its storm symbols, in the scan's top-left beside
    the tool strip. Hidden until the strip's 🔑; `on_hide` is called when
    its own ✕ hides it, so the strip's button can follow."""

    W = 330
    ROW = 19
    HEAD = 24
    PAD = 6

    def __init__(self, parent=None, on_hide=None):
        super().__init__(parent)
        self.on_hide = on_hide
        self.rows = KEY_ROWS
        self.setFixedSize(self.W, self.HEAD + self.ROW * len(self.rows)
                          + self.PAD)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.setToolTip("The pane's storm symbols. 🔑 on the strip, or the "
                        "✕ here, hides it.")
        self.hide()

    def close_rect(self):
        return QRectF(self.W - 22, 3, 18, 18)

    def mousePressEvent(self, ev):                          # noqa: N802
        if self.close_rect().contains(QPointF(ev.position())):
            self.hide()
            if self.on_hide is not None:
                self.on_hide()
        ev.accept()                    # never a drag on the scan under it

    def paintEvent(self, _ev):                              # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(_key_pen("#9fb3c0", 1.0))
        p.setBrush(QBrush(QColor(8, 12, 16, 222)))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.W - 1, self.height() - 1),
                          6.0, 6.0)
        f = QFont()
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        p.setPen(_key_pen("#e6f7ff", 1.0))
        p.drawText(QRectF(10, 2, self.W - 40, self.HEAD - 2),
                   int(Qt.AlignmentFlag.AlignVCenter), "Storm symbols")
        cr = self.close_rect()
        p.setPen(_key_pen("#9fb3c0", 1.4))
        p.drawLine(QPointF(cr.left() + 5, cr.top() + 5),
                   QPointF(cr.right() - 5, cr.bottom() - 5))
        p.drawLine(QPointF(cr.right() - 5, cr.top() + 5),
                   QPointF(cr.left() + 5, cr.bottom() - 5))
        f.setBold(False)
        p.setFont(f)
        y = self.HEAD
        for kind, text in self.rows:
            cy = y + self.ROW / 2.0
            p.save()
            draw_key_symbol(p, kind, QPointF(24.0, cy))
            p.restore()
            p.setPen(_key_pen("#e6f7ff", 1.0))
            p.drawText(QRectF(46, y, self.W - 52, self.ROW),
                       int(Qt.AlignmentFlag.AlignVCenter), text)
            y += self.ROW
        p.end()


# --------------------------------------------------------------------------
# The picked cell's trends: GR2Analyst's cell-trends window, off the volume
# jsons the lane already keeps (nexrad_storms.cell_trend). One sparkline a
# row over the last hour: max dBZ, its height, echo top, FrostByte's
# delta-V (and a hail probability where the feed has one). Intensifying or
# collapsing at a glance (Evan, 2026-09-30).
# --------------------------------------------------------------------------
TREND_ROWS = (
    ("dbz", "dBZ", "#ffffff", "{:.0f}"),
    ("hgt", "dBZ hgt", "#7fd4ff", "{:.1f} kft"),
    ("top", "top", "#35d04a", "{:.0f} kft"),
    ("dv", "ΔV", "#ff5a5a", "{:.0f} kt"),
    ("posh", "POSH", "#ffd400", "{:.0f}%"),
)


class CellTrends(QWidget):
    """Sparklines for the picked cell (set_trend). Hidden without a pick
    or with fewer than two volumes of it."""

    ROW = 18
    LABEL_W = 52
    VALUE_W = 56

    def __init__(self, parent=None):
        super().__init__(parent)
        self._id = None
        self._rows = []
        self._lanes = []
        self.setToolTip("The picked cell over the last hour, one volume a "
                        "point: max reflectivity, its height, echo top, "
                        "FrostByte's couplet strength, hail probability. "
                        "Rising left to right is intensifying.")
        self.hide()

    def set_trend(self, cell_id, rows):
        self._id = cell_id
        self._rows = list(rows or ())
        self._lanes = [r for r in TREND_ROWS
                       if sum(1 for p in self._rows
                              if p.get(r[0]) is not None) >= 2]
        show = bool(cell_id) and len(self._rows) >= 2 and bool(self._lanes)
        self.setFixedHeight(16 + self.ROW * len(self._lanes) + 4 if show
                            else 0)
        self.setVisible(show)
        self.update()

    def lanes(self):
        return [r[0] for r in self._lanes]

    def paintEvent(self, _ev):                              # noqa: N802
        if not self._lanes:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor("#05080b"))
        f = QFont()
        f.setPixelSize(11)
        p.setFont(f)
        span = max(1.0, -min(r["min"] for r in self._rows))
        p.setPen(QPen(QColor("#00BFFF")))
        p.drawText(QRectF(4, 0, self.width() - 8, 16),
                   int(Qt.AlignmentFlag.AlignVCenter),
                   f"Cell {self._id} — last {span:.0f} min, "
                   f"{len(self._rows)} volumes")
        x0 = self.LABEL_W
        x1 = self.width() - self.VALUE_W - 4
        y = 16
        for key, label, color, fmt in self._lanes:
            pts = [(r["min"], float(r[key])) for r in self._rows
                   if r.get(key) is not None]
            vals = [v for _m, v in pts]
            lo, hi = min(vals), max(vals)
            if hi - lo < 1e-6:
                lo, hi = lo - 1.0, hi + 1.0
            top, bot = y + 3, y + self.ROW - 3
            path = None
            for m, v in pts:
                px = x0 + (x1 - x0) * (1.0 + m / span)
                py = bot - (bot - top) * (v - lo) / (hi - lo)
                q = QPointF(px, py)
                if path is None:
                    path = QPainterPath(q)
                else:
                    path.lineTo(q)
            p.setPen(QPen(QColor("#1e2833"), 1.0))
            p.drawLine(QPointF(x0, bot + 0.5), QPointF(x1, bot + 0.5))
            pen = QPen(QColor(color), 1.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            for m, v in pts:
                px = x0 + (x1 - x0) * (1.0 + m / span)
                py = bot - (bot - top) * (v - lo) / (hi - lo)
                p.drawEllipse(QPointF(px, py), 1.6, 1.6)
            p.setPen(QPen(QColor("#9fb3c0")))
            p.drawText(QRectF(4, y, self.LABEL_W - 6, self.ROW),
                       int(Qt.AlignmentFlag.AlignVCenter
                           | Qt.AlignmentFlag.AlignRight), label)
            p.setPen(QPen(QColor(color)))
            p.drawText(QRectF(x1 + 4, y, self.VALUE_W, self.ROW),
                       int(Qt.AlignmentFlag.AlignVCenter),
                       fmt.format(vals[-1]))
            y += self.ROW
        p.end()
