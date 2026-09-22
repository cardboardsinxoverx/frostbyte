"""fb_railform.py — the rail's form language: a flow row re-set as a block.

WHAT THIS REPLACES. The left-rail tabs (Specialty Plots' eight sub-tabs, the
Mesoanalysis strip) were built as one wrapping row per product — eighteen
controls written for the full width of a tab, dropped into a ~270px column and
left to fold wherever the width ran out. Every fold point was an accident:
labels landed at the ends of lines they had nothing to do with, Generate sank
to wherever the wrap put it, and no two products lined up with each other.
Evan, 2026-09-06: "it's very sloppy... reorganize and redone completely."

THE FORM. blockify() re-sets one such row, in place, as a small form:

    ┌ RailBlock ────────────────────────────┐
    │ Product name                 Generate │   the head row: what it is and
    │ [field ────────────────────────────]  │   the button that runs it, first
    │ caption [small] [small]               │   — never below the fold
    │ [toggle] [toggle]                     │   switches share a line
    │ [tool button] [tool button]           │   secondary actions share a line
    │ footnote, muted, wrapped              │   the fine print goes last
    └───────────────────────────────────────┘

The row WIDGET is reused, not replaced — every child keeps its object, its
signals and its attribute binding, so the saved-picker state, the hub's
aim-and-flash registries (_specialty_named_rows and friends) and every
Generate handler are untouched. Only the arrangement is new.

Why classification and not a rewrite of forty call sites: the rows all share
one grammar already — a bold tag, captioned pickers, switches, outline tools,
muted fine print, an accent Generate — because _hrow/_btn/_combo built them.
This module reads that grammar back and lays it out on purpose.

Its own module for the same reason fb_flow is: frostbyte_gui and fb_mapwin
both need it, neither imports the other.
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

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QFrame, QHBoxLayout,
                             QLabel, QLayout, QLineEdit, QPushButton,
                             QSizePolicy, QVBoxLayout, QWidget)

from fb_flow import FlowLayout

QT_MAX_W = 16777215          # QWIDGETSIZE_MAX — Qt's "no maximum"

# A control whose asked-for width is at most this is a "small" — a numeric
# box, a Z-time combo — and smalls PACK, several to a line, instead of each
# claiming a line the way a full picker does.
SMALL_W = 120

# The app's spacing scale, mirrored (see build() — this module is imported by
# frostbyte_gui, so it cannot import the scale back out of it).
PAD_XS, PAD_S, PAD_M, PAD_L = 4, 8, 12, 18

# A caption is a label ABOUT the control after it ("FHR", "lead:"). Anything
# longer than this is a sentence about the product, which is a footnote.
CAPTION_CHARS = 24

# A button that is only a glyph (⟳, 🗺, 📅) belongs beside the field it acts
# on, not on a line of its own.
ICON_CHARS = 2

# The accent buttons that mean "run this product" — pulled up into the head
# row so the action is always visible, never below the block's own fold.
# Every registered rail row carries one again (frostbyte_gui's
# _give_row_a_generate), beside the bar under the product display rather
# than instead of it. One spelling only: "Plot" was here for Skew-T, the one
# row that ever said something else, and that word is gone from the app.
PRIMARY_TEXTS = {"Generate"}


def group_tag(text, first=False):
    """A quiet group heading for a hand-built rail card: small-caps label
    with a hairline running to the right edge. Sits BETWEEN control groups,
    so it opens with a little air above it — except the first one."""
    w = QWidget()
    h = QHBoxLayout(w)
    h.setContentsMargins(2, 0 if first else PAD_L, 2, PAD_XS)
    h.setSpacing(PAD_S)
    lab = QLabel(text.upper())
    lab.setObjectName("GroupTag")
    h.addWidget(lab, 0)
    rule = QFrame()
    rule.setObjectName("TagRule")
    rule.setFixedHeight(1)
    h.addWidget(rule, 1)
    return w


def flow_run(widgets, spacing=PAD_S):
    """A line of small same-kind widgets (switches, tool buttons) that wraps
    when the column is narrower than the run. The sizePolicy dance is what
    makes the wrap REPORT its height — QWidgetItem only asks heightForWidth
    when the policy says the widget has one."""
    w = QWidget()
    w.setObjectName("Row")          # transparent — see frostbyte_gui QSS
    f = FlowLayout(w, spacing)
    f.setContentsMargins(0, 0, 0, 0)
    sp = w.sizePolicy()
    sp.setHeightForWidth(True)
    sp.setVerticalPolicy(QSizePolicy.Policy.Minimum)
    w.setSizePolicy(sp)
    for c in widgets:
        f.addWidget(c)
    return w


def let_expand(w):
    """Free a picker from the width it was pinned to for a full-width row and
    let it fill the block's line instead."""
    w.setMinimumWidth(0)
    w.setMaximumWidth(QT_MAX_W)
    sp = w.sizePolicy()
    sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
    w.setSizePolicy(sp)
    if isinstance(w, QComboBox):
        # A combo's MINIMUM tracks its longest item, so one long mission
        # name or product label would quietly push the whole block — and
        # with it the rail's inner widget — wider than the column, and the
        # scrollbar would sit on top of the clipped edge. Pin the minimum
        # to a few characters instead: the closed box elides, the line
        # width governs, and the POPUP keeps a readable floor (callers that
        # asked for a wider view, like the recon mission list's 560, keep
        # theirs — max() never narrows).
        w.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        # Six characters of FLOOR, not of display: at rest the line hands
        # the combo all its slack. The floor only matters against the rail's
        # width budget, where a captioned line must never outgrow the column.
        w.setMinimumContentsLength(6)
        w.view().setMinimumWidth(max(w.view().minimumWidth(), 240))


def _wanted_width(w):
    """The width the row-builder asked for, or QT_MAX_W if it never did."""
    return w.maximumWidth()


def _is_bold_label(w):
    return isinstance(w, QLabel) and "bold" in (w.styleSheet() or "").lower()


def _is_note_label(w):
    return (isinstance(w, QLabel)
            and w.objectName() in ("Muted", "Faint"))


def _is_icon_btn(w):
    return (isinstance(w, QPushButton)
            and len(w.text().strip()) <= ICON_CHARS)


def _is_primary_btn(w):
    return (isinstance(w, QPushButton)
            and w.objectName() not in ("Outline", "Ghost")
            and w.text().strip() in PRIMARY_TEXTS)


def _drop_layout(row):
    """Empty the row's current layout of its items and delete it, leaving the
    children parented to the row and the row free to take a new layout. Qt's
    documented way to replace a layout is to destroy the old one."""
    old = row.layout()
    kids = []
    while old.count():
        it = old.takeAt(0)
        w = it.widget()
        if w is not None:
            kids.append(w)
    from PyQt6 import sip
    sip.delete(old)
    return kids


class _Block:
    """The lines of one block, gathered then emitted."""

    def __init__(self, usable):
        self.usable = usable
        self.title = None            # the bold tag QLabel, if the row has one
        self.primary = None          # the Generate/Plot button, if it has one
        self.lines = []              # [("field", QWidget)...] in order
        self.toggles = []            # every QCheckBox, one shared run
        self.tools = []              # outline/extra buttons, one shared run
        self.notes = []              # muted fine print, always last
        self._pack = None            # (hbox, used px) of an open small-line
        self._last_field = None      # hbox of the last field line (for icons)

    # -- gathering ---------------------------------------------------------
    def _new_line(self):
        w = QWidget()
        w.setObjectName("Row")      # transparent — see frostbyte_gui QSS
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(PAD_S)
        self.lines.append(w)
        self._last_field = h
        return h

    def add_field(self, w, caption=None):
        wanted = _wanted_width(w)
        small = (isinstance(w, (QComboBox, QLineEdit))
                 and wanted <= SMALL_W)
        if not small and isinstance(w, (QComboBox, QLineEdit)):
            let_expand(w)
            h = self._new_line()
            if caption is not None:
                h.addWidget(caption)
            h.addWidget(w, 1)
            self._pack = None
            return
        # Smalls pack: as many on a line as the column takes, then wrap to a
        # fresh one. Non-picker fixed widgets (RangeSlider) ride the same
        # road but never expand.
        need = min(wanted, self.usable) + (
            caption.sizeHint().width() + 6 if caption is not None else 0)
        if self._pack is not None and self._pack[1] + need + 6 <= self.usable:
            h, used = self._pack
            # the open line ends with a stretch; keep it at the end
            st = h.takeAt(h.count() - 1)
            if caption is not None:
                h.addWidget(caption)
            h.addWidget(w)
            h.addItem(st)
            self._pack = (h, used + need + 6)
            self._last_field = h
        else:
            h = self._new_line()
            if caption is not None:
                h.addWidget(caption)
            h.addWidget(w)
            h.addStretch(1)
            self._pack = (h, need)

    def add_icon(self, btn):
        """A glyph button rides at the end of the field line it acts on."""
        if self._last_field is not None:
            h = self._last_field
            # keep a trailing stretch (small-pack lines have one) at the end
            last = h.itemAt(h.count() - 1)
            if last is not None and last.spacerItem() is not None:
                st = h.takeAt(h.count() - 1)
                h.addWidget(btn)
                h.addItem(st)
            else:
                h.addWidget(btn)
            if self._pack is not None and self._pack[0] is h:
                # the glyph takes real room on the open pack line — count it,
                # or the next small "fits" arithmetic that is no longer true
                # and the line overruns the column
                self._pack = (h, self._pack[1]
                              + btn.sizeHint().width() + 6)
        else:
            self.tools.append(btn)

    # -- emitting ----------------------------------------------------------
    def build(self, row):
        v = QVBoxLayout(row)
        # The block's walls and the gap between its lines come off the app's
        # spacing scale (frostbyte_gui.PAD_*), duplicated here as literals
        # because this module is imported BY frostbyte_gui and must not
        # import it back. Keep the two in step.
        v.setContentsMargins(PAD_M, PAD_M, PAD_M, PAD_M)
        v.setSpacing(PAD_S)
        if self.title is not None or self.primary is not None:
            head = QHBoxLayout()
            head.setContentsMargins(0, 0, 0, 0)
            head.setSpacing(PAD_S)
            if self.title is not None:
                head.addWidget(self.title)
            head.addStretch(1)
            if self.primary is not None:
                head.addWidget(self.primary)
            v.addLayout(head)
        for w in self.lines:
            v.addWidget(w)
        if self.tools:
            # Tools ahead of switches: a tool acts on the fields just above
            # it (Map fills the ICAO box, Active storms… fills the entry),
            # where a switch just rides along with Generate. A tool as wide
            # as the column stacks full-width; the small ones share a
            # wrapping line.
            wide, narrow = [], []
            for b in self.tools:
                (wide if b.sizeHint().width() > self.usable * 0.55
                 else narrow).append(b)
            for b in wide:
                # Its OWN line, filling it. A FlowLayout hands every child its
                # sizeHint, so an Expanding policy inside one buys nothing —
                # the three storm buttons all stopped at their own text width
                # and left a ragged column of dead space beside them.
                b.setMinimumWidth(0)
                b.setMaximumWidth(QT_MAX_W)
                sp = b.sizePolicy()
                sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
                b.setSizePolicy(sp)
                v.addWidget(b)
            if len(narrow) > 1 and (
                    sum(b.sizeHint().width() for b in narrow)
                    + PAD_S * (len(narrow) - 1) <= self.usable):
                v.addWidget(flow_run(narrow))
            else:
                for b in narrow:
                    b.setMinimumWidth(0)
                    b.setMaximumWidth(QT_MAX_W)
                    sp = b.sizePolicy()
                    sp.setHorizontalPolicy(QSizePolicy.Policy.Expanding)
                    b.setSizePolicy(sp)
                    v.addWidget(b)
        if self.toggles:
            v.addWidget(flow_run(self.toggles))
        for n in self.notes:
            n.setWordWrap(True)
            v.addWidget(n)
        row.setObjectName("RailBlock")
        row.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)


def starts_titled(row):
    """Whether a flow row opens with a bold product tag. A row that does NOT
    is the second half of the product above it (the meso animation strip, the
    cross-section model strip) — written as its own _hrow only because one
    line ran out of tab — and the rail folds the two back into one block."""
    lay = row.layout()
    first = lay.itemAt(0).widget() if lay is not None and lay.count() else None
    return _is_bold_label(first)


def merge_into(dst, src):
    """Move every widget of `src`'s flow row onto the end of `dst`'s, so
    blockify() reads the pair as one product. `src` is left empty."""
    sl, dl = src.layout(), dst.layout()
    while sl.count():
        w = sl.takeAt(0).widget()
        if w is not None:
            dl.addWidget(w)


def blockify(row, usable):
    """Re-set one flow row as a rail block, in place. See module docstring.

    `usable` is the column width the block's lines have to work with; it
    decides which fields count as small enough to share a line."""
    kids = _drop_layout(row)
    blk = _Block(usable)

    # The head: a leading bold tag is the block's name; the trailing accent
    # Generate/Plot joins it up top. Scan for the primary FIRST so a Generate
    # never falls through to the tools run.
    if kids and _is_bold_label(kids[0]):
        blk.title = kids.pop(0)
    for i in range(len(kids) - 1, -1, -1):
        if _is_primary_btn(kids[i]):
            blk.primary = kids.pop(i)
            break

    caption = None
    for w in kids:
        if isinstance(w, QLabel):
            text = w.text().strip()
            if not text:
                w.hide()                       # spacing shims have no job here
            elif _is_note_label(w) or len(text) > CAPTION_CHARS:
                if not _is_note_label(w):
                    w.setObjectName("Muted")   # long plain labels are notes
                blk.notes.append(w)
            else:
                caption = w                    # names the next control
                w.setObjectName("Muted")
            continue
        if isinstance(w, QCheckBox):
            blk.toggles.append(w)
            continue
        if isinstance(w, QPushButton):
            if _is_icon_btn(w):
                blk.add_icon(w)
            else:
                blk.tools.append(w)
            continue
        blk.add_field(w, caption)
        caption = None
    if caption is not None:                    # a caption with nothing after
        blk.notes.append(caption)

    blk.build(row)
    return row
