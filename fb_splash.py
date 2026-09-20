"""FrostByte — the boot window. What the app is doing before it is a window.

The launcher used to appear the instant Qt could draw it and then spend the
next several seconds loading itself in front of the user: the plotting stack
imports, eight tabs build, and the Satellite & Radar tab reaches out to SLIDER
and RainViewer for the imagery it draws its sector boxes on. That work has to
happen either way; doing it behind an empty window just meant the first thing a
forecaster saw was a half-built app with "Loading current imagery…" under a
blank map.

So it happens here instead, the way GIMP does it: one small themed window with
a progress bar, and the real launcher opens once — already warm — when this one
closes. It is an ordinary top-level window, not a frameless Qt splash screen,
because a boot that can take a few seconds needs to be minimizable and closable
like anything else on the desktop.

WHY THIS MODULE IS IMPORT-LIGHT. It is imported from the top of
frostbyte_gui.py, ABOVE the heavy half of that module, and it creates the
QApplication itself — the whole point is to be on screen before the expensive
imports run. So it pulls in nothing but PyQt6 widgets and reads the same
frostbyte_theme.json the launcher does (a small duplicate palette rather than
an import of frostbyte_gui, which would defeat the exercise).

THE PROGRESS NUMBERS ARE NOT MEASURED. `step()` is called at hand-picked points
with hand-picked fractions; the bar is an honest ordering of the work, not a
timer. What keeps it from reading as a hang is `wait()`, which runs the event
loop while an off-thread fetch lands and creeps the bar toward — never onto —
the next milestone.

Nothing here is load-bearing: every entry point degrades to "no splash, start
the app" rather than taking the launcher down with it. A missing theme, a
missing icon, or a Qt that cannot build the window all end the same way.
"""

import json
import os
import sys
import time

from PyQt6.QtCore import (Qt, QEvent, QEventLoop, QPointF, QRectF, QSize,
                          QTimer, QT_VERSION_STR)
from PyQt6.QtGui import (QColor, QCursor, QIcon, QLinearGradient, QPainter,
                         QPainterPath, QPen, QPixmap)
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                             QProgressBar, QVBoxLayout, QWidget)

_HERE = os.path.dirname(os.path.abspath(__file__))
_THEME_FILE = os.path.join(_HERE, "frostbyte_theme.json")
_ICON_DIR = os.path.join(_HERE, "icons", "app")

# The subset of brand tokens this window uses, with the same values as
# frostbyte_gui's fallback table. Duplicated deliberately — see the module
# docstring on why this file does not import the launcher.
_FALLBACK = {
    "bg": "#14161C", "surface": "#1C1F28", "inset": "#0F1116",
    "border": "#2C3242", "cyan": "#1FC4E8", "accent": "#3E37B3",
    "text": "#E6E9F0", "text_muted": "#9AA3B4", "text_faint": "#6B7385",
}

_THEME = {}
try:
    with open(_THEME_FILE, "r", encoding="utf-8") as _f:
        _data = json.load(_f)
    _THEME = dict(_data.get("FrostByte", {})) if isinstance(_data, dict) else {}
except Exception:
    pass          # the fallback palette is the same colors; never worth failing


def _C(token):
    return _THEME.get(token) or _FALLBACK.get(token, "#FF00FF")


def _runtime_line():
    """What is already loaded at the moment the box appears — the interpreter
    and the Qt underneath it. Stands as the detail line through the first
    blocking imports, which happen before frostbyte_gui can name a stage."""
    try:
        v = sys.version_info
        return (f"Python {v.major}.{v.minor}.{v.micro} · Qt {QT_VERSION_STR}"
                " · PyQt6 widgets + QtWebEngine")
    except Exception:
        return ""


# Who the app is to a Linux desktop. Left unset, Qt names the application after
# argv[0], so the window class was "frostbyte_gui.py": GNOME could not tie the
# window to frostbyte.desktop (generic icon in the dock, "Add to Favorites"
# pinning the wrong thing) and Qt's per-app folders came out as
# ~/.local/share/frostbyte_gui.py. The X11 window class is the application name
# and the Wayland app id is the desktop file name, so both are set, and
# packaging/linux/frostbyte.desktop's StartupWMClass has to match APP_NAME
# (test_packaging.py holds the two together).
APP_NAME = "FrostByte"
DESKTOP_FILE_NAME = "frostbyte"


def set_app_identity():
    """Name the application for the desktop before any window exists.

    Not on Windows: taskbar grouping there is the AppUserModelID set in
    begin(), and Qt's per-app cache folder would be
    %LOCALAPPDATA%\\FrostByte\\cache -- inside the per-user install directory.
    """
    if os.name == "nt":
        return
    try:
        QApplication.setApplicationName(APP_NAME)
        QApplication.setDesktopFileName(DESKTOP_FILE_NAME)
    except Exception:
        pass       # cosmetic; never a reason to lose the boot window


def app_icon():
    """The FrostByte icon at every generated size (empty QIcon if absent)."""
    ic = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256, 512):
        path = os.path.join(_ICON_DIR, f"frostbyte_{size}.png")
        if os.path.exists(path):
            ic.addFile(path, QSize(size, size))
    return ic


def _quit_requested():
    """Has SIGTERM/SIGINT/SIGHUP asked the app to close? Read off fb_watchdog
    through sys.modules rather than imported: this module stays import-light,
    and without the watchdog there is no such request to honor."""
    watchdog = sys.modules.get("fb_watchdog")
    try:
        return bool(watchdog is not None and watchdog.quit_requested())
    except Exception:
        return False


class _BootCard(QFrame):
    """The card the boot window is made of, and the field behind its contents.

    It paints its own fill and border rather than taking them from the window's
    style sheet, because the particle field has to land between the two: over
    the surface color, under the 2 px accent edge, and clipped to the same
    rounded rect so the corners stay round. One code path either way -- with no
    field (fb_boot_field missing, or FB_BOOT_FIELD=0) the card paints exactly
    what the style sheet used to.

    The bottom third carries a scrim. The status line, the bar and the runtime
    line all sit down there, and a field running loose behind small text is the
    difference between atmosphere and noise.
    """

    _RADIUS = 10.0
    _BORDER = 2.0

    def __init__(self, fill, border):
        super().__init__()
        self.setObjectName("BootCard")
        self._fill = QColor(fill)
        self._border = QColor(border)
        self._driver = None
        self.setMouseTracking(True)

    def start_field(self, cyan, accent):
        """Attach the field, if this build has one. Safe to call twice."""
        if self._driver is not None:
            return
        try:
            import fb_boot_field
        except Exception:
            return             # a backdrop is never a reason to lose the boot
        self._driver = fb_boot_field.attach(self, cyan=cyan, accent=accent)

    def stop_field(self):
        if self._driver is not None:
            try:
                self._driver.stop()
            except Exception:
                pass
            self._driver = None

    def watch_children(self):
        """Let the cursor stir the field over the labels too.

        The labels cover most of the card, so tracking only the card itself
        would mean the field ignores the pointer everywhere it actually is.
        """
        for child in self.findChildren(QLabel):
            child.setMouseTracking(True)
            child.installEventFilter(self)

    def eventFilter(self, obj, ev):
        if self._driver is not None and ev.type() == QEvent.Type.MouseMove:
            try:
                pos = self.mapFromGlobal(obj.mapToGlobal(ev.position().toPoint()))
                self._driver.field.stir(pos.x(), pos.y())
            except Exception:
                pass
        return False

    # -- the field's own events -------------------------------------------
    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._driver is not None:
            try:
                self._driver.field.resize(self.width(), self.height(),
                                          self.devicePixelRatioF())
            except Exception:
                pass

    def mouseMoveEvent(self, ev):
        if self._driver is not None:
            p = ev.position()
            self._driver.field.stir(p.x(), p.y())
        super().mouseMoveEvent(ev)

    def leaveEvent(self, ev):
        if self._driver is not None:
            self._driver.field.release()
        super().leaveEvent(ev)

    def _scrim(self, pr, rect, clear_at, solid_at, alpha):
        """Fill `rect` with the card's own color, transparent at `clear_at` and
        `alpha` at `solid_at` -- the field dimmed back down wherever text has
        to be read over it."""
        grad = QLinearGradient(clear_at[0], clear_at[1], solid_at[0], solid_at[1])
        c0 = QColor(self._fill)
        c0.setAlpha(0)
        c1 = QColor(self._fill)
        c1.setAlpha(alpha)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        pr.fillRect(rect, grad)

    def paintEvent(self, ev):
        pr = QPainter(self)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        r = QRectF(self.rect()).adjusted(self._BORDER / 2.0, self._BORDER / 2.0,
                                         -self._BORDER / 2.0, -self._BORDER / 2.0)
        path = QPainterPath()
        path.addRoundedRect(r, self._RADIUS, self._RADIUS)

        pr.fillPath(path, self._fill)
        if self._driver is not None:
            img = self._driver.field.image()
            if img is not None:
                pr.save()
                pr.setClipPath(path)
                pr.drawImage(QPointF(0.0, 0.0), img)
                # Two scrims of the card's own fill, painted back over the
                # field: one up the bottom edge, under the status line, bar and
                # runtime line, and one in from the left edge, behind the
                # emblem and the title. What is left is the open middle and
                # right of the card, which is where the field belongs.
                w, h = float(self.width()), float(self.height())
                self._scrim(pr, QRectF(0.0, h * 0.42, w, h * 0.58),
                            (0.0, h * 0.42), (0.0, h), 214)
                self._scrim(pr, QRectF(0.0, 0.0, w * 0.46, h),
                            (w * 0.46, 0.0), (0.0, 0.0), 190)
                pr.restore()

        pen = QPen(self._border)
        pen.setWidthF(self._BORDER)
        pr.setPen(pen)
        pr.drawPath(path)
        pr.end()


class BootWindow(QWidget):
    """The loading box: emblem, title, status line, bar.

    A plain top-level QWidget, so the window manager gives it the native
    minimize / maximize / close buttons — the ask was a real window, not a
    borderless banner. It stays resizable for the same reason (a fixed size is
    what makes a window manager drop the maximize button), and the layout
    stretches cleanly if someone does maximize it mid-boot.
    """

    _BAR_MAX = 1000        # fine-grained so the creep in wait() reads as motion

    def __init__(self):
        super().__init__()
        self.cancelled = False
        self._closing = False      # set by Boot.finish(): our close, not theirs
        self.setWindowTitle("FrostByte")
        self.setWindowIcon(app_icon())
        self.setMinimumSize(430, 210)
        self.resize(540, 250)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        # The card carries the border, the fill and the particle field; the
        # window itself is only a frame for it, which keeps the rounded edge
        # off the WM's title bar.
        card = _BootCard(_C('surface'), _C('accent'))
        self._card = card
        outer.addWidget(card)
        lay = QVBoxLayout(card)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        head = QHBoxLayout()
        head.setSpacing(14)
        emblem = QLabel()
        pix = QPixmap(os.path.join(_ICON_DIR, "frostbyte_128.png"))
        if not pix.isNull():
            emblem.setPixmap(pix.scaled(
                72, 72, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            emblem.setFixedSize(72, 72)
            head.addWidget(emblem, 0, Qt.AlignmentFlag.AlignTop)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        # The app's own wordmark, not a second one. The header bar in the
        # running launcher is two labels -- FROST in the text color, BYTE in
        # the brand cyan, bold on 2 px of tracking -- and the boot box now
        # spells it the same way, at the size this window has room for. A
        # single cyan "FrostByte" was the only place in the product where the
        # mark was set differently from itself.
        mark = QHBoxLayout()
        mark.setContentsMargins(0, 0, 0, 0)
        mark.setSpacing(0)
        m1 = QLabel("FROST")
        m1.setObjectName("BootWordmark")
        m2 = QLabel("BYTE")
        m2.setObjectName("BootWordmarkSub")
        mark.addWidget(m1)
        mark.addWidget(m2)
        mark.addStretch(1)
        tagline = QLabel("Weather analysis workbench")
        tagline.setObjectName("BootTagline")
        titles.addLayout(mark)
        titles.addWidget(tagline)
        titles.addStretch(1)
        head.addLayout(titles, 1)
        lay.addLayout(head)

        rule = QFrame()
        rule.setObjectName("BootRule")
        rule.setFixedHeight(2)
        lay.addWidget(rule)

        lay.addStretch(1)
        self._status = QLabel("Starting up…")
        self._status.setObjectName("BootStatus")
        self._status.setWordWrap(True)
        lay.addWidget(self._status)

        self._bar = QProgressBar()
        self._bar.setObjectName("BootBar")
        self._bar.setRange(0, self._BAR_MAX)
        self._bar.setValue(0)
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(12)
        lay.addWidget(self._bar)

        self._detail = QLabel(_runtime_line())
        self._detail.setObjectName("BootDetail")
        self._detail.setWordWrap(True)
        lay.addWidget(self._detail)

        self.setStyleSheet(f"""
        QWidget {{ background-color: {_C('bg')}; color: {_C('text')};
                   font-family: "Segoe UI", "DejaVu Sans", sans-serif; }}
        /* The card paints its own fill, field and border -- see _BootCard.
           It is declared transparent here so nothing auto-fills the rounded
           corners behind it; the window's own bg shows through there. */
        QFrame#BootCard {{ background: transparent; border: none; }}
        QLabel {{ background: transparent; }}
        /* Same split and the same tracking as QLabel#Wordmark /
           QLabel#WordmarkSub in frostbyte_gui's header bar. */
        QLabel#BootWordmark {{ font-size: 26px; font-weight: bold;
                               color: {_C('text')}; letter-spacing: 2px; }}
        QLabel#BootWordmarkSub {{ font-size: 26px; font-weight: bold;
                                  color: {_C('cyan')}; letter-spacing: 2px; }}
        QLabel#BootTagline {{ font-size: 12px; color: {_C('text_muted')}; }}
        QFrame#BootRule {{ background-color: {_C('cyan')}; border: none;
                           border-radius: 1px; }}
        QLabel#BootStatus {{ font-size: 13px; color: {_C('text')}; }}
        QLabel#BootDetail {{ font-size: 11px; color: {_C('text_faint')}; }}
        QProgressBar#BootBar {{ background-color: {_C('inset')};
                                border: 1px solid {_C('border')};
                                border-radius: 6px; }}
        QProgressBar#BootBar::chunk {{ background-color: {_C('cyan')};
                                       border-radius: 5px; }}
        """)
        self._center()

    def _center(self):
        """Open on the screen the pointer is on, dead center — the launcher
        centers itself the same way, and a boot box that lands on the wrong
        monitor is a boot box the user does not see."""
        try:
            screen = (QApplication.screenAt(QCursor.pos())
                      or QApplication.primaryScreen())
            avail = screen.availableGeometry()
            self.move(avail.x() + (avail.width() - self.width()) // 2,
                      avail.y() + (avail.height() - self.height()) // 2)
        except Exception:
            pass

    def closeEvent(self, ev):
        """Closing the boot box aborts the launch. It is the only stop button
        there is while the app is still assembling itself, so it has to mean
        something; Boot.step()/wait() notice the flag and exit at the next
        stage boundary."""
        if not self._closing:
            self.cancelled = True
        self._card.stop_field()
        super().closeEvent(ev)

    def start_field(self):
        """Light the backdrop. Called once the window is mapped and painted,
        so the first frame a user sees is the plain card and the field arrives
        into it rather than with it."""
        try:
            self._card.start_field(_C('cyan'), _C('accent'))
            self._card.watch_children()
        except Exception:
            pass

    # -- driven by Boot ----------------------------------------------------
    def set_stage(self, text, detail=None):
        if text is not None:
            self._status.setText(text)
        if detail is not None:
            self._detail.setText(detail)

    def set_frac(self, frac):
        self._bar.setValue(int(max(0.0, min(1.0, frac)) * self._BAR_MAX))

    def frac(self):
        return self._bar.value() / float(self._BAR_MAX)


class Boot:
    """The boot sequence's handle: a window, a bar, and a budget.

    Held by frostbyte_gui from its own import through to the moment the
    launcher window is on screen. Every method is safe to call on a boot whose
    window the user already closed — the abort happens at the next `step()` or
    `wait()`, not inside whatever import is running at the time.
    """

    def __init__(self, app, win):
        self.app = app
        self.win = win

    # -- discrete stages ---------------------------------------------------
    def step(self, text, frac, detail=None):
        """Move to a named stage. Repaints, because the caller is about to go
        blocking (an import, a tab build) and nothing else will."""
        self._bail_if_cancelled()
        try:
            self.win.set_stage(text, detail)
            self.win.set_frac(frac)
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
        except Exception:
            pass

    # -- waiting on something off-thread -----------------------------------
    def wait(self, done, timeout, text=None, upto=None, detail=None):
        """Run the event loop until `done()` is true, `timeout` seconds pass,
        or the user closes the boot window. Returns True if `done()` won.

        This is where the network waits happen, so it is also the only place
        the bar can actually animate: each poll closes a fixed fraction of the
        gap to `upto`, which approaches it without ever arriving. The bar
        therefore keeps moving for as long as a fetch is outstanding and still
        has somewhere to go when the fetch lands.
        """
        self._bail_if_cancelled()
        if text is not None or detail is not None:
            self.step(text, self.win.frac(), detail)
        try:
            if done():
                if upto is not None:
                    self.win.set_frac(upto)
                return True
        except Exception:
            return False

        loop = QEventLoop()
        deadline = time.monotonic() + max(0.0, float(timeout))
        state = {"ok": False}

        def _poll():
            try:
                finished = bool(done())
            except Exception:
                finished = True                    # a broken predicate is not
            if finished:                           # worth stalling the boot on
                state["ok"] = True
                loop.quit()
                return
            # A signal's quit is checked here too: before app.exec() runs,
            # the QCoreApplication.quit() the watchdog queues is a no-op.
            if (self.win.cancelled or _quit_requested()
                    or time.monotonic() >= deadline):
                loop.quit()
                return
            if upto is not None:
                cur = self.win.frac()
                self.win.set_frac(cur + (upto - cur) * 0.05)

        timer = QTimer()
        timer.setInterval(60)
        timer.timeout.connect(_poll)
        timer.start()
        loop.exec()
        timer.stop()

        self._bail_if_cancelled()
        if upto is not None:
            self.win.set_frac(upto)
        return state["ok"]

    # -- end of the sequence ----------------------------------------------
    def finish(self, text="Ready."):
        """Last frame, then the box goes away. Called after the launcher's own
        window is up, so the desktop never flashes empty between the two."""
        # The boot's own allocation is over: arm the memory watch's jump rule
        # (looked up, not imported -- this module stays import-light).
        watch = sys.modules.get("fb_memwatch")
        if watch is not None:
            try:
                watch.arm()
            except Exception:
                pass
        try:
            self.win.set_stage(text, "")
            self.win.set_frac(1.0)
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 30)
            self.win._closing = True        # our own close, not the user's
            self.win.close()
            self.win.deleteLater()
            self.app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        except Exception:
            pass

    def _bail_if_cancelled(self):
        """The user closed the boot box, or a signal asked the app to close:
        either way the launch is abandoned the same way."""
        signalled = _quit_requested()
        if signalled:
            # The watchdog's forced exit used to take the lanes the boot had
            # started (the world-base warm, above all) down with it; a boot
            # that now unwinds cleanly must not leave them running instead.
            watchdog = sys.modules.get("fb_watchdog")
            try:
                watchdog.kill_descendants()
            except Exception:
                pass
        if getattr(self.win, "cancelled", False) or signalled:
            # SystemExit unwinds cleanly from wherever the boot happens to be,
            # including out of a module-level import in frostbyte_gui.
            sys.exit(0)


def begin(argv=None):
    """Create the QApplication, put the boot window on screen, return a Boot.

    Call this BEFORE the caller's expensive imports and before any other
    QWidget exists — but AFTER QtWebEngineWidgets is imported, which Qt 6
    requires to happen ahead of the QApplication. Returns None if anything at
    all goes wrong, and the caller starts the app the old way.
    """
    try:
        argv = list(argv if argv is not None else sys.argv) or ["frostbyte"]
        # Windows: bind taskbar grouping to our own AppUserModelID before the
        # first window exists, or the boot box (and then the launcher) inherits
        # the host python's taskbar icon.
        if os.name == "nt":
            try:
                import ctypes
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                    "FrostByte.WeatherLauncher")
            except Exception:
                pass
        # Before the QApplication, as Qt recommends; the window class is read
        # when the first window is created, which is the BootWindow below.
        set_app_identity()
        app = QApplication.instance() or QApplication(argv)
        app.setWindowIcon(app_icon())
        win = BootWindow()
        win.show()
        win.raise_()
        win.activateWindow()
        # Two passes: one to map the window, one to paint it. Without this the
        # box can sit unpainted through the first blocking import.
        for _ in range(2):
            app.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 40)
        # After the box is up, never before: the field's first resize wants the
        # card's real size, and the boot must not wait on a backdrop.
        win.start_field()
        return Boot(app, win)
    except Exception as e:
        print(f"[FrostByte] boot window unavailable: {e}", file=sys.stderr)
        return None
