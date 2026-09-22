"""fb_flow.py -- FlowLayout: a row of widgets that wraps instead of squeezing.

Its own module because panels in different files need it and none imports the
others. frostbyte_gui builds the Satellite & Radar cards with it, and
fb_railform's switch/tool runs ride it inside every rail block; fb_mapwin is
imported BY frostbyte_gui (lazily, so a test can build panels without paying
for the tab), so the layout cannot live in any one of them without an import
going the wrong way. (The Mesoanalysis sector strip used it too until the
2026-09 rail redo re-set that strip as fb_railform cards.)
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

from PyQt6.QtCore import Qt, QPoint, QRect, QSize
from PyQt6.QtWidgets import QLayout, QSizePolicy, QWidget, QWidgetItem


class FlowLayout(QLayout):
    """A row that wraps instead of squeezing.

    Written for the fixed left rails -- Satellite & Radar's, and the
    Mesoanalysis panel's. Both are strips of combos and switches built for the
    full width of a tab, dropped into a column under 300px wide; in a
    QHBoxLayout every widget in such a row gets crushed toward its minimum and
    the strip becomes unreadable. Wrapping puts each control on the next line
    instead, which is what turns one horizontal card into COD's stacked left
    menu without rewriting how the card is built.

    Deliberately minimal: heightForWidth (that IS the wrap), and spacers
    dropped on the way in, because `addStretch` in a wrapping row means
    nothing. Everything else is the standard Qt flow-layout shape.
    """

    def __init__(self, parent=None, spacing=6):
        super().__init__(parent)
        self._items = []
        self._breaks = set()          # widgets that must start a line
        self._pin = None              # the floor WE last asked the parent for
        self.setSpacing(spacing)

    def set_break_before(self, w):
        """`w` starts a line rather than tucking onto the end of the last one.

        Captions want this. "Sector" is a label for the combo AFTER it, and
        flowed purely by width it landed at the end of the previous line —
        "0.0°, 75.2°W geostationary  Sector" read as one phrase about the
        satellite's position, which is not what it says at all.
        """
        self._breaks.add(w)

    def clear_breaks(self):
        """Forget every forced line break.

        The specialty rail sets these to stack a narrow column; when the map
        is hidden the same rows are handed the whole tab and want to flow
        horizontally again, which they cannot do while a caption is still
        pinned to the start of a line.
        """
        self._breaks.clear()
        self.invalidate()

    def addItem(self, item):
        # A spacer in a row that wraps has nothing to stretch against; keeping
        # it would just leave a phantom gap mid-line.
        if not isinstance(item, QWidgetItem):
            return
        self._items.append(item)

    def addStretch(self, _stretch=0):
        """Accepted and ignored — QBoxLayout's, which the cards call. The rows
        were written to push a trailing button to the right edge of a full-width
        card; in the rail they wrap instead, and there is no right edge left to
        push anything to."""

    def count(self):
        return len(self._items)

    def itemAt(self, i):
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):
        return Qt.Orientation(0)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, w):
        return self._lay(QRect(0, 0, w, 0), test=True)

    def setGeometry(self, rect):
        super().setGeometry(rect)
        used = self._lay(rect, test=False)
        # Pin the row's floor to the height this wrap ACTUALLY needs.
        #
        # A wrap's height is a function of the width it is given, and Qt never
        # asks at the right width: QLayout::totalSizeHint() asks
        # heightForWidth at the layout's PREFERRED width — the widest item on
        # it — so a row that would like 272px but is handed 234 answers for
        # 272, which is a line short of the truth. The parent then allots the
        # short answer and the last line is clipped. In the rail that is the
        # Satellite card's Generate button, cut down to a few pixels of colour
        # under the product combo.
        #
        # A minimum height is the one statement the parent cannot cache its
        # way around. Compared against what WE last asked for, because the
        # wrap also changes when the CONTENT does — these rows are filled
        # after they are first laid out, and a combo that grows from 40px to
        # 249px when its bird is picked pushes the button after it onto a
        # line of its own.
        #
        # AND COMPARED AGAINST OUR OWN LAST ANSWER, NEVER AGAINST THE WIDGET.
        #
        # Reading the floor back off the parent is the obvious guard and it is
        # a trap. Under the default size constraint QLayout::activate()
        # re-applies the layout's own totalMinimumSize to its parent on every
        # pass, so the floor set here is wiped before the next one: the guard
        # then sees "a real change" every single time, invalidate() schedules
        # another pass, and that pass wipes it again. Traced on the Satellite
        # rail — two rows at 268px alternating used=35 and used=74, reading
        # before=0 / after=35 and before=0 / after=74 on all 400 passes
        # sampled, with the main thread pinned at 100% of one core for as long
        # as the app was up. The window drew once and then never answered
        # again, which is what "FrostByte froze" was.
        #
        # So: a genuinely NEW height is worth a fresh pass. The same height,
        # wiped by activate(), is worth restoring quietly — the restore is the
        # correction, the invalidate is what would make it a loop.
        par = self.parentWidget()
        if par is None:
            return
        if self._pin != used:
            self._pin = used
            par.setMinimumHeight(used)
            self.invalidate()
            par.updateGeometry()
        elif par.minimumHeight() != used:
            par.setMinimumHeight(used)

    def sizeHint(self):
        return self.minimumSize()

    def minimumSize(self):
        """The widest single item, and the height that width wraps to.

        The height matters: a QScrollArea sizing its inner widget asks for
        minimumSize before it ever asks heightForWidth, and a one-line answer
        there is what lets the column clip its own last row.
        """
        s = QSize()
        for it in self._items:
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        s += QSize(m.left() + m.right(), m.top() + m.bottom())
        geo = self.geometry()
        if geo.width() > 0:
            s.setHeight(max(s.height(), self.heightForWidth(geo.width())))
        return s

    def _lay(self, rect, test):
        """Place (or just measure) the items; returns the height used."""
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = eff.x(), eff.y(), 0
        gap = self.spacing()
        for it in self._items:
            hint = it.sizeHint()
            w = min(hint.width(), eff.width())      # never wider than the rail
            nxt = x + w
            over = nxt > eff.right() + 1
            starts = it.widget() in self._breaks and x > eff.x()
            if (over or starts) and line_h > 0:
                x, y = eff.x(), y + line_h + gap    # wrap
                nxt = x + w
                line_h = 0
            # A word-wrapped label is taller than its one-line sizeHint says
            # once it is squeezed to the rail; ask it, or the tail of the text
            # is clipped ("(MRMS · ~2-min cadence · full-res loo|").
            h = it.heightForWidth(w) if it.hasHeightForWidth() else hint.height()
            if not test:
                it.setGeometry(QRect(QPoint(x, y), QSize(w, h)))
            x = nxt + gap
            line_h = max(line_h, h)
        return y + line_h - rect.y() + m.bottom()
