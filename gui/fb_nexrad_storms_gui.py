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
from datetime import datetime

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QAbstractItemView, QHeaderView, QLabel,
                             QTableWidget, QTableWidgetItem, QTextBrowser,
                             QVBoxLayout, QWidget)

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
        v.addWidget(self._head)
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
        self.arrivals = QTextBrowser()
        self.arrivals.setOpenLinks(False)
        v.addWidget(self.arrivals, 2)
        self._say_arrivals()

    # ---- what is up ----------------------------------------------------
    def volume(self):
        return self._body

    def selected(self):
        return self._sel

    def set_volume(self, body, note=""):
        """Show volume json `body` (None: nothing for this scan). The pick
        and the sort survive a new volume: cell IDs carry across volumes,
        which is the point of them."""
        if body is self._body and not note:
            return
        self._body = body
        t = self.table
        sort_col = t.horizontalHeader().sortIndicatorSection()
        sort_ord = t.horizontalHeader().sortIndicatorOrder()
        sorted_by_reader = self._reader_sorted and sort_col >= 0
        t.blockSignals(True)
        t.setSortingEnabled(False)
        cells = sorted((body or {}).get("cells") or (),
                       key=lambda c: (bool(c.get("tvs")) or ns.fb_tvs(c),
                                      bool(c.get("rot")),
                                      c.get("meso_rank") or 0,
                                      c.get("posh") or 0, c.get("dbz") or 0),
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
        rot = c.get("rot")
        if rot:
            kind = ("ETVS" if rot.get("etvs") else "TVS") if ns.fb_tvs(c) \
                else "rotation"
            head += (f"<br><span style='color:#ff5a5a'>FrostByte {kind}"
                     f"</span>: ΔV {rot.get('dv_kt')} kt, "
                     f"{rot.get('low_dv_kt')} kt at its base, "
                     f"{rot.get('tilts')} tilts")
        rows = [head]
        saved = ns.saved_places() if saved is None else saved
        if saved:
            got = ns.arrivals(c, lat, lon, [s[0] for s in saved],
                              [s[1] for s in saved], [s[2] for s in saved],
                              kinds=["saved"] * len(saved), valid=valid,
                              only_hits=False)
            named = {e["name"] for e in got}
            rows.append("<br><b>Your saved places</b>")
            for e in got:
                rows.append(f"&nbsp;&nbsp;{html.escape(e['name'])} — "
                            f"{html.escape(ns.eta_text(e))}")
            for name, _la, _lo in saved:
                if name not in named:
                    rows.append(f"&nbsp;&nbsp;{html.escape(name)} — not in "
                                "its path this hour")
        towns = ns.town_arrivals(c, lat, lon, self.towns(), valid=valid)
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
