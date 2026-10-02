"""fb_nexrad_tools_gui.py — the NEXRAD pane's side buttons, as widgets.

COD's single-site page stacks six round buttons down the left edge of the
scan. NexradToolStrip is that strip; the dialogs below are what four of them
open. The answers (warnings, status text, product notes, the save) come from
nexrad_tools, which knows nothing about Qt.

The strip does not decide anything about WHAT is loaded: every button calls
the owner's `on_tool(name, button)` and the launcher, which owns site and
product, answers it.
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
import threading

from PyQt6.QtCore import Qt, QObject, pyqtSignal
from PyQt6.QtWidgets import (QAbstractItemView, QComboBox, QDialog,
                             QDialogButtonBox,
                             QHBoxLayout, QHeaderView, QLabel, QPlainTextEdit,
                             QPushButton, QSpinBox, QSplitter, QTableWidget,
                             QTableWidgetItem, QToolButton, QVBoxLayout,
                             QWidget)

import nexrad_tools

# (name, glyph, tooltip) top to bottom, in COD's order.
TOOLS = (
    ("map", "🗺", "Site map — pick a radar on the map"),
    ("warnings", "⚠", "Active severe weather warnings and special weather "
                     "statements — load a radar that sees one"),
    ("info", "?", "Product description — what this product is and how to "
                  "read it"),
    ("status", "!", "Radar status message — the site's latest NWS outage / "
                    "free-text notice (FTM)"),
    ("share", "🔗", "Share — copy this scan as you see it, or the same "
                    "view on COD"),
    ("save", "⤓", "Save the loop as you see it — zoom, panes, bar and "
                   "all: pick how many scans, then GIF, MP4 or ZIP"),
    # FrostByte's own, past COD's six: the key to the storm symbols
    # (fb_nexrad_storms_gui.StormKey), then GR's vertical cross-section.
    ("probe", "⌖", "Probe — then click a spot on the scan: every moment at "
                   "every tilt over it (Z, V, SW, ZDR, CC, KDP and the "
                   "beam's height), off the Level II volume in the cache. "
                   "Click ⌖ again to put it away."),
    ("key", "🔑", "Key — what the storm symbols, zones and warning colors "
                  "on the scan mean. Click again to hide it."),
    ("xsect", "⟋", "Cross-section — then drag a line across the scan: the "
                   "Level II volume behind it, sliced along that line "
                   "(reflectivity, dealiased or storm-relative velocity, "
                   "dual-pol). Click ⟋ again to cancel."),
)

_BUTTON_STYLE = (
    "QToolButton { background: rgba(8,12,16,200); color:#e6f7ff;"
    " border:1px solid #9fb3c0; border-radius:%dpx;"
    " font-size:14px; font-weight:bold; padding:0; }"
    "QToolButton:hover { background: rgba(0,120,160,220);"
    " border-color:#00BFFF; }")
_LIT_STYLE = (
    "QToolButton { background: rgba(0,120,160,230); color:#ffffff;"
    " border:1px solid #00BFFF; border-radius:%dpx;"
    " font-size:14px; font-weight:bold; padding:0; }"
    "QToolButton:hover { background: rgba(0,150,200,240); }")


class NexradToolStrip(QWidget):
    """The round buttons (TOOLS), stacked. `on_tool(name, button)` is set by the
    owner; the button is passed so a menu can open beside it."""

    SIZE = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self.on_tool = None
        self.buttons = {}
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        for name, glyph, tip in TOOLS:
            b = QToolButton(self)
            b.setText(glyph)
            b.setToolTip(tip)
            b.setFixedSize(self.SIZE, self.SIZE)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_BUTTON_STYLE % (self.SIZE // 2))
            b.clicked.connect(lambda _c=False, n=name, w=b: self._fire(n, w))
            v.addWidget(b)
            self.buttons[name] = b
        self.adjustSize()

    def set_lit(self, name, on):
        """A button shown as ON (the key while it is up)."""
        b = self.buttons.get(name)
        if b is not None:
            b.setStyleSheet((_LIT_STYLE if on else _BUTTON_STYLE)
                            % (self.SIZE // 2))

    def _fire(self, name, button):
        if self.on_tool is not None:
            self.on_tool(name, button)


class _Relay(QObject):
    done = pyqtSignal(object)


class Progress(QObject):
    """A worker's count of what it has done, carried to the GUI thread:
    connect `step` to something that shows it, hand `report` to the work."""
    step = pyqtSignal(int, int)

    def report(self, done, total):
        try:
            self.step.emit(int(done), int(total))
        except RuntimeError:
            pass                          # owner already gone


def run_off_thread(owner, work, on_done):
    """work() on a daemon thread, on_done(result) back on the GUI thread.
    The relay is parented to `owner`, so a closed dialog drops the answer
    instead of painting into a deleted widget."""
    relay = _Relay(owner)
    relay.done.connect(on_done)

    def _go():
        try:
            out = work()
        except Exception as e:                                # noqa: BLE001
            out = e
        try:
            relay.done.emit(out)
        except RuntimeError:
            pass                          # owner already gone
    threading.Thread(target=_go, daemon=True).start()
    return relay


class TextDialog(QDialog):
    """A titled block of read-only text: the product description, and the
    radar status message (which arrives off-thread, so it opens on a
    'checking…' line and fills in)."""

    def __init__(self, parent, title, heading, text="", mono=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(640, 440)
        v = QVBoxLayout(self)
        self.heading = QLabel(heading)
        self.heading.setStyleSheet("font-size:15px; font-weight:bold;")
        self.heading.setWordWrap(True)
        v.addWidget(self.heading)
        self.body = QPlainTextEdit()
        self.body.setReadOnly(True)
        if mono:
            self.body.setStyleSheet("font-family: monospace;")
        self.body.setPlainText(text)
        v.addWidget(self.body, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        v.addWidget(bb)

    def set_text(self, text):
        self.body.setPlainText(text)


def status_text(icao, got):
    """What the status dialog says for a radar_status() answer."""
    if got is None:
        return ("Could not reach the NWS product feed. Try again in a "
                "moment.")
    if not got:
        return (f"No radar status message for {icao} in the NWS feed "
                "(it keeps about two weeks of FTMs). The radar has no "
                "outage or notice on file.")
    when = got.get("issued")
    stamp = when.strftime("%H:%MZ %d %b %Y") if when else "unknown time"
    return f"Issued {stamp}\n\n{got.get('text', '')}"


class WarningsDialog(QDialog):
    """COD's "Active Severe Weather Warnings": one row per warning, the full
    text under the table for the selected row, and a load button per radar
    that sees it. `on_site(icao)` loads that radar; the dialog then closes.

    The storm-based Special Weather Statements follow the warnings: the pane
    draws them (the dashed chartreuse boxes), so the list names them too."""

    COLUMNS = ("Type", "Counties affected", "Tornado", "Hail", "Wind",
               "Radar(s)", "Issued by", "Issued", "Expires")

    def __init__(self, parent, on_site, current=None):
        super().__init__(parent)
        self.setWindowTitle("Active Severe Weather Warnings")
        self.resize(1180, 680)
        self._on_site = on_site
        self._current = (current or "").upper()
        self.rows = []
        v = QVBoxLayout(self)
        self.note = QLabel("Checking the NWS alert feed…")
        v.addWidget(self.note)
        split = QSplitter(Qt.Orientation.Vertical)
        self.table = QTableWidget(0, len(self.COLUMNS))
        self.table.setHorizontalHeaderLabels(self.COLUMNS)
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._show_text)
        split.addWidget(self.table)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setPlaceholderText("Select a warning for its full text")
        split.addWidget(self.text)
        split.setSizes([420, 200])
        v.addWidget(split, 1)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        bb.rejected.connect(self.reject)
        v.addWidget(bb)
        self._relay = run_off_thread(self, nexrad_tools.active_warnings,
                                     self.set_rows)

    def set_rows(self, rows):
        if isinstance(rows, Exception) or rows is None:
            self.note.setText("Could not reach the NWS alert feed.")
            return
        self.rows = rows
        mine = sum(1 for w in rows if self._current in w["radars"])
        sps = sum(1 for w in rows
                  if w["event"] in nexrad_tools.STATEMENT_EVENTS)
        warn = len(rows) - sps
        said = f"{warn} active warning{'s' if warn != 1 else ''}"
        if sps:
            said += (f" and {sps} special weather statement"
                     f"{'s' if sps != 1 else ''}")
        self.note.setText(
            said + (f" · {mine} in range of {self._current}"
                    if self._current and mine else "")
            + " · pick a radar to load it")
        self.table.setRowCount(len(rows))
        for r, w in enumerate(rows):
            vals = (w["event"].replace(" Warning", ""), w["areas"],
                    w["tornado"], "" if w["hail"].startswith("0.00") else
                    w["hail"], w["wind"], None, w["office"],
                    w["issued"].strftime("%H:%MZ %a %d") if w["issued"] else "",
                    w["expires"].strftime("%H:%MZ %a %d") if w["expires"] else "")
            for c, val in enumerate(vals):
                if val is None:
                    self.table.setCellWidget(r, c, self._radar_cell(w))
                    continue
                it = QTableWidgetItem(val)
                if c == 0:
                    it.setForeground(_EVENT_COLOR.get(w["event"], Qt.GlobalColor.white))
                self.table.setItem(r, c, it)
        self.table.resizeRowsToContents()

    def _radar_cell(self, w):
        cell = QWidget()
        h = QHBoxLayout(cell)
        h.setContentsMargins(2, 0, 2, 0)
        h.setSpacing(3)
        for icao in w["radars"]:
            b = QPushButton(icao)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(f"Load {icao}")
            if icao == self._current:
                b.setStyleSheet("font-weight:bold; color:#00BFFF;")
            b.clicked.connect(lambda _c=False, s=icao: self._pick(s))
            h.addWidget(b)
        if not w["radars"]:
            h.addWidget(QLabel("—"))
        h.addStretch(1)
        return cell

    def _pick(self, icao):
        self.picked = icao
        if self._on_site is not None:
            self._on_site(icao)
        self.accept()

    def _show_text(self):
        idx = self.table.selectionModel().selectedRows()
        if not idx:
            return
        w = self.rows[idx[0].row()]
        head = w["headline"] or w["event"]
        self.text.setPlainText(f"{head}\n\n{w['text']}".strip())


def _qcolor(hexstr):
    from PyQt6.QtGui import QColor
    return QColor(hexstr)


_EVENT_COLOR = {
    "Tornado Warning": _qcolor("#ff3b3b"),
    "Severe Thunderstorm Warning": _qcolor("#ffa500"),
    "Flash Flood Warning": _qcolor("#2ecc71"),
    "Snow Squall Warning": _qcolor("#e080ff"),
    # wwa_overlay.STATEMENT_COLORS: the chartreuse the pane draws them in
    "Special Weather Statement": _qcolor("#7fff00"),
}


class SaveDialog(QDialog):
    """COD's "Save Data": how many scans, then ZIP, GIF or MP4. `kind` is set
    to 'zip', 'gif' or 'mp4' when the reader picks one.

    What is saved is the view: the zoom the reader is at, every pane of a
    dual or quad view, each with its bar and scale. `size` (the view's
    width and height) adds the choice of saving it as shown or at twice the
    pixels -- the labels and lines come out sharper, not bigger -- and
    `scale` says which (1.0 or 2.0).

    MP4 is grayed, and says why on its face, where the machine has no ffmpeg
    to encode with — the same way the share menu grays a COD link for a radar
    COD does not carry. A button that fails after the reader has already
    chosen how many scans to keep is worse than one that never offered."""

    def __init__(self, parent, loaded, size=None):
        super().__init__(parent)
        self.setWindowTitle("Save Data")
        self.kind = None
        self.scale = 1.0
        v = QVBoxLayout(self)
        v.addWidget(QLabel("Select # of frames to save, then choose file "
                           "type.\nThe newest scans are kept, as the pane "
                           "shows them: zoom, panes, bar and all."))
        row = QHBoxLayout()
        row.addWidget(QLabel("Frames"))
        self.frames = QSpinBox()
        self.frames.setRange(1, max(1, int(loaded)))
        self.frames.setValue(max(1, int(loaded)))
        row.addWidget(self.frames)
        row.addWidget(QLabel(f"of {int(loaded)} loaded"))
        row.addStretch(1)
        v.addLayout(row)
        self.sizes = None
        if size and size[0] > 0 and size[1] > 0:
            w, h = int(size[0]), int(size[1])
            row = QHBoxLayout()
            row.addWidget(QLabel("Size"))
            self.sizes = QComboBox()
            self.sizes.addItem(f"As shown — {w}×{h}", 1.0)
            self.sizes.addItem(f"Sharp (2×) — {2 * w}×{2 * h}", 2.0)
            self.sizes.setToolTip(
                "Sharp draws the same view with twice the pixels: type and "
                "lines come out crisper, not larger.\nThe map itself is as "
                "sharp as the scans were drawn, and a GIF at 2× is about "
                "four times the file.")
            self.sizes.currentIndexChanged.connect(
                lambda _i: setattr(self, "scale",
                                   float(self.sizes.currentData() or 1.0)))
            row.addWidget(self.sizes)
            row.addStretch(1)
            v.addLayout(row)
        btns = QHBoxLayout()
        have_ffmpeg = bool(nexrad_tools.ffmpeg_exe())
        for kind, label, tip in (
                ("zip", "ZIP", "The scans as PNGs, one file each, as the "
                               "pane shows them"),
                ("gif", "GIF", "One animated loop, newest scan held"),
                ("mp4", "MP4" if have_ffmpeg else "MP4 — needs ffmpeg",
                 "One H.264 video, newest scan held — every color the scans "
                 "have, in about half a GIF's size" if have_ffmpeg else
                 "No ffmpeg on this machine. Install ffmpeg, or: pip "
                 "install imageio-ffmpeg")):
            b = QPushButton(label)
            b.setToolTip(tip)
            b.setEnabled(kind != "mp4" or have_ffmpeg)
            b.clicked.connect(lambda _c=False, k=kind: self._pick(k))
            btns.addWidget(b)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        v.addLayout(btns)

    def _pick(self, kind):
        self.kind = kind
        self.accept()


# --------------------------------------------------------------------------
# The ⌖ probe's readout: GR2Analyst's data probe, over the pane where the
# reader clicked. One row a tilt, one column a moment, off
# nexrad_l2_analysis.probe (the cache only, never a fetch).
# --------------------------------------------------------------------------
PROBE_HEADS = {"REF": "Z dBZ", "VEL": "V kt", "SW": "SW kt", "ZDR": "ZDR dB",
               "RHO": "CC", "KDP": "KDP"}


class ProbePanel(QWidget):
    """A frameless readout inside the pane: header line, then a table of
    tilts x moments. `set_result` fills it; its ✕ hides it."""

    ROW = 17
    PAD = 6

    def __init__(self, parent=None):
        super().__init__(parent)
        self._head = ""
        self._rows = []
        self._moments = []
        self._note = ""
        self._cols = []
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.hide()

    def rows(self):
        return list(self._rows)

    def set_result(self, head, rows=None, moments=(), note=""):
        self._head = head or ""
        self._rows = list(rows or ())
        self._moments = [m for m in moments if m in PROBE_HEADS]
        self._note = note or ""
        self._cols = ["tilt", "hgt kft"] + [PROBE_HEADS[m]
                                            for m in self._moments]
        w = 16 + 46 + 56 + 58 * len(self._moments)
        if self._note:
            w = max(w, 16 + min(360, 7 * len(self._note)))
        w = max(w, 16 + 7 * len(self._head))
        h = self.PAD + 20 + (self.ROW * (len(self._rows) + 1)
                             if self._rows else 0) \
            + (self.ROW if self._note else 0) + self.PAD
        self.setFixedSize(int(w), int(h))
        self.update()

    def close_rect(self):
        from PyQt6.QtCore import QRectF
        return QRectF(self.width() - 20, 3, 16, 16)

    def mousePressEvent(self, ev):                          # noqa: N802
        if self.close_rect().contains(ev.position()):
            self.hide()
        ev.accept()

    def paintEvent(self, _ev):                              # noqa: N802
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(QPen(QColor("#9fb3c0"), 1.0))
        p.setBrush(QBrush(QColor(8, 12, 16, 228)))
        p.drawRoundedRect(QRectF(0.5, 0.5, self.width() - 1,
                                 self.height() - 1), 6.0, 6.0)
        f = QFont()
        f.setPixelSize(11)
        f.setBold(True)
        p.setFont(f)
        p.setPen(QPen(QColor("#00BFFF")))
        p.drawText(QRectF(8, 2, self.width() - 30, 20),
                   int(Qt.AlignmentFlag.AlignVCenter), self._head)
        cr = self.close_rect()
        p.setPen(QPen(QColor("#9fb3c0"), 1.4))
        p.drawLine(QPointF(cr.left() + 4, cr.top() + 4),
                   QPointF(cr.right() - 4, cr.bottom() - 4))
        p.drawLine(QPointF(cr.right() - 4, cr.top() + 4),
                   QPointF(cr.left() + 4, cr.bottom() - 4))
        f.setBold(False)
        f.setFamily("monospace")
        p.setFont(f)
        y = self.PAD + 20
        if self._rows:
            xs = [8, 8 + 46, 8 + 46 + 56]
            for k in range(1, len(self._moments)):
                xs.append(xs[-1] + 58)
            p.setPen(QPen(QColor("#9fb3c0")))
            for x, name in zip(xs, self._cols):
                p.drawText(QRectF(x, y, 56, self.ROW),
                           int(Qt.AlignmentFlag.AlignVCenter), name)
            y += self.ROW
            for r in self._rows:
                p.setPen(QPen(QColor("#e6f7ff")))
                p.drawText(QRectF(xs[0], y, 46, self.ROW),
                           int(Qt.AlignmentFlag.AlignVCenter),
                           f"{r['tilt']:.1f}°")
                p.drawText(QRectF(xs[1], y, 56, self.ROW),
                           int(Qt.AlignmentFlag.AlignVCenter),
                           f"{r['h_kft']:.1f}")
                for x, m in zip(xs[2:], self._moments):
                    v = (r.get("vals") or {}).get(m)
                    if v is None:
                        text, color = "·", "#5a6a75"
                    elif v == "RF":
                        text, color = "RF", "#c080ff"
                    else:
                        text, color = f"{v:g}", "#e6f7ff"
                    p.setPen(QPen(QColor(color)))
                    p.drawText(QRectF(x, y, 56, self.ROW),
                               int(Qt.AlignmentFlag.AlignVCenter), text)
                y += self.ROW
        if self._note:
            p.setPen(QPen(QColor("#ffd400")))
            p.drawText(QRectF(8, y, self.width() - 16, self.ROW),
                       int(Qt.AlignmentFlag.AlignVCenter), self._note)
        p.end()
