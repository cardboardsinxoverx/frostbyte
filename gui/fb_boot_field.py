"""FrostByte — the living field behind the boot window.

A particle field: a few hundred motes pulled around a drifting attractor,
each one drawn as the short segment between where it was last frame and where
it is now, over a buffer that fades rather than clears. The fade is what turns
segments into streaks, and the streaks are the whole picture.

It is a port of a Canvas 2D sketch to QPainter, and it keeps the sketch's
physics: attraction with a soft falloff, a perpendicular swirl that makes the
field orbit instead of collapse, a per-particle wander so no two motes trace
the same arc, drag, a speed ceiling, and a wrap at the edges. The constants
came from a 1280x720 page and are scaled here by the card's diagonal, so the
motion reads the same in a 540 px box as it did full screen.

WHY IT IS BUILT THE WAY IT IS. fb_splash exists to be on screen before the
plotting stack imports, so it pulls in nothing but PyQt6 widgets; a backdrop
for it has to obey the same rule. There is no numpy here and no QtWebEngine --
a web view would want a profile and a GPU process at the exact moment the app
has neither to spare. Just lists of floats and one QImage.

WHAT COSTS WHAT. Antialiased strokes are cheap in Qt's raster engine until the
pen has a round cap, at which point every segment becomes a stroked path and
the frame cost goes up six-fold. So the pens here are square-capped (a stalled
mote still paints a dot, which is what the round cap was really for), and the
particles are bucketed by heading and speed into one pen each so a frame is
~70 setPen calls instead of one per particle. The rest is `budget`: the field
measures its own frame cost and sheds particles until it fits, because the CPU
it is drawing on is the one importing matplotlib.

WHAT IT IS READING. The field is not decoration on a timer: its pace is the
lane budget. fb_limits knows how many background renders are alive and how many
may be, and `LaneSensor` turns that into the energy the vortex runs at -- a
slow drift with nothing started, a full field with every slot taken -- with a
ring thrown out every time a new lane appears. So a boot that looks becalmed is
a boot waiting on the network, and one that is churning looks like it.

WHEN IT MOVES. Only while an event loop is running. Through fb_splash's
blocking stages -- the imports, the tab build -- nothing in Qt gets a turn and
the field holds still, exactly as the progress bar does. It animates through
Boot.wait(), which is where the boot actually spends its seconds.

Nothing here is load-bearing. `attach()` returns None if anything at all goes
wrong, and FB_BOOT_FIELD=0 turns it off outright.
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

import math
import os
import random
import sys
import time

from PyQt6.QtCore import Qt, QLineF, QPointF, QTimer
from PyQt6.QtGui import QColor, QImage, QPainter, QPen

# The reference page the constants were tuned on. Everything in `_Tuning` is
# px/s at this size and gets scaled by the real card's diagonal.
_REF_DIAG = math.hypot(1280.0, 720.0)

# Buckets. Heading decides hue, speed decides width and brightness; the pens
# are built once for every (heading, speed) pair and reused every frame.
_HUE_BUCKETS = 18
_SPEED_BUCKETS = 4

_COUNT_CEILING = 760          # what it opens with on a machine that can take it
_COUNT_FLOOR = 180            # what it will not shed below; fewer reads as dust
_FRAME_BUDGET_MS = 16.0       # a third of a 30 fps tick, spent on the field

# What a field with no sensor on it runs at: lively, and never changing. A
# boot that cannot see the lanes should not look like a boot with nothing to do.
_ENERGY_FREE = 0.60
_ENERGY_IDLE = 0.12           # sensor attached, nothing running: a slow drift


def enabled():
    """FB_BOOT_FIELD=0 (or false/off/no) turns the backdrop off."""
    v = os.environ.get("FB_BOOT_FIELD", "").strip().lower()
    return v not in ("0", "false", "off", "no")


class BootField:
    """The field itself: a buffer, a bag of particles, and a frame budget.

    Owns no widget. The caller gives it a size, ticks it, and blits `image()`
    wherever it wants the field to appear -- which keeps the physics testable
    without a window on screen.
    """

    def __init__(self, cyan="#1FC4E8", accent="#3E37B3", count=_COUNT_CEILING):
        self.w = 1
        self.h = 1
        self.dpr = 1.0
        self.time = 0.0
        self.buf = None
        self.count = max(_COUNT_FLOOR, min(_COUNT_CEILING, int(count)))
        self.particles = []
        self._pens = []
        self._frame_ms = 0.0          # EMA of what a tick actually costs
        self._scale = 1.0
        # Where the field is being pulled. Drifts on its own; the pointer takes
        # it over while the cursor is inside the card (see stir()).
        self._pointer = None
        self._pointer_vx = 0.0
        self._pointer_vy = 0.0
        # How hard the field is running, 0..1. Whoever owns the field decides
        # what that means -- fb_splash points it at the lane budget -- and the
        # value it is asked for is approached rather than jumped to, so a lane
        # starting is a surge and not a cut.
        self.energy = _ENERGY_FREE
        self._energy_want = _ENERGY_FREE
        self.ripples = []
        self._build_pens(cyan, accent)

    # -- palette -----------------------------------------------------------
    def _build_pens(self, cyan, accent):
        """One pen per (heading bucket, speed bucket).

        The hue span runs from the brand cyan to the brand accent, so the field
        is the same two colors as the rest of the window. Hue comes off the
        heading and rotates with time by shifting the bucket index, which costs
        nothing; speed decides how wide, how bright and how opaque a mote is,
        so the fast ones streak white-hot and the drifting ones stay faint.
        """
        self._ring = QColor(cyan)
        h0 = QColor(cyan).hueF()
        h1 = QColor(accent).hueF()
        if h1 < h0:
            h1 += 1.0
        self._pens = []
        for hi in range(_HUE_BUCKETS):
            # Squared so most of the field sits at the cyan end and the indigo
            # is the exception, the way the app's own accents are used.
            f = (hi / float(_HUE_BUCKETS - 1)) ** 2
            hue = (h0 + (h1 - h0) * f) % 1.0
            row = []
            for si in range(_SPEED_BUCKETS):
                e = si / float(_SPEED_BUCKETS - 1)
                col = QColor()
                col.setHsvF(hue, 0.58 - 0.40 * e, 0.74 + 0.26 * e,
                            0.42 + 0.44 * e)
                pen = QPen(col)
                pen.setWidthF(0.9 + 1.4 * e)
                # Square, not round: a round cap makes every segment a stroked
                # path and costs six times the frame. Square still paints the
                # stalled motes as dots.
                pen.setCapStyle(Qt.PenCapStyle.SquareCap)
                row.append(pen)
            self._pens.append(row)

    # -- geometry ----------------------------------------------------------
    def resize(self, w, h, dpr=1.0):
        """Size the buffer to the card. Rebuilds and reseeds; the field is a
        backdrop, not a document, so there is nothing to preserve."""
        w = max(1, int(w))
        h = max(1, int(h))
        dpr = max(1.0, min(float(dpr or 1.0), 2.0))
        if w == self.w and h == self.h and abs(dpr - self.dpr) < 1e-6 and self.buf is not None:
            return
        self.w, self.h, self.dpr = w, h, dpr
        self._scale = math.hypot(w, h) / _REF_DIAG
        buf = QImage(int(w * dpr), int(h * dpr),
                     QImage.Format.Format_ARGB32_Premultiplied)
        buf.setDevicePixelRatio(dpr)
        buf.fill(Qt.GlobalColor.transparent)
        self.buf = buf
        self.seed()

    def seed(self):
        """Scatter the field. Particles are flat lists, not objects: the tick
        touches every one of them every frame and attribute lookup is the
        difference between fitting in the budget and not."""
        w, h = self.w, self.h
        v = 26.0 * self._scale
        self.particles = [
            # x, y, vx, vy, px, py, seed
            [random.random() * w, random.random() * h,
             (random.random() - 0.5) * v, (random.random() - 0.5) * v,
             0.0, 0.0, random.random()]
            for _ in range(self.count)
        ]
        for p in self.particles:
            p[4], p[5] = p[0], p[1]

    # -- the pointer -------------------------------------------------------
    def stir(self, x, y):
        """The cursor is over the card: it becomes the attractor."""
        if self._pointer is not None:
            self._pointer_vx = x - self._pointer[0]
            self._pointer_vy = y - self._pointer[1]
        self._pointer = (float(x), float(y))

    def release(self):
        """The cursor left. The attractor goes back to its own drift."""
        self._pointer = None
        self._pointer_vx = self._pointer_vy = 0.0

    # -- how hard it is running --------------------------------------------
    def set_energy(self, want):
        """Ask for an energy, 0..1. Reached over about a second, not at once."""
        self._energy_want = max(0.0, min(1.0, float(want)))

    def burst(self, x=None, y=None):
        """Shove the field out from a point and leave an expanding ring.

        fb_splash fires one every time a background lane starts, which is what
        makes the backdrop a reading rather than a screensaver: a render
        beginning is a thing you can see happen.
        """
        if x is None or y is None:
            # Out in the open right of the card, clear of the scrim the emblem
            # and the title sit behind.
            x = self.w * (0.45 + random.random() * 0.5)
            y = self.h * (0.15 + random.random() * 0.7)
        impulse = 460.0 * (0.55 + self.energy)
        for p in self.particles:
            dx = p[0] - x
            dy = p[1] - y
            d = math.hypot(dx, dy) + 8.0
            f = impulse / (d * 0.35) / d
            p[2] += dx * f
            p[3] += dy * f
        self.ripples.append([x, y, 6.0, 1.0])
        if len(self.ripples) > 4:
            del self.ripples[0]

    def _attractor(self):
        if self._pointer is not None:
            return self._pointer
        t = self.time
        return (self.w * 0.5 + math.cos(t * 0.42) * self.w * 0.30,
                self.h * 0.5 + math.sin(t * 0.63) * self.h * 0.26)

    # -- the frame ---------------------------------------------------------
    def tick(self, dt):
        """Advance the physics by `dt` seconds and stroke the result.

        Returns False if there is nothing to show yet, which is the caller's
        cue not to bother repainting.
        """
        if self.buf is None or not self.particles:
            return False
        t0 = time.perf_counter()
        dt = max(0.0, min(float(dt), 0.05))     # a long stall is one frame, not a jump
        self.time += dt
        # Ease toward whatever was asked for, and age the rings.
        self.energy += (self._energy_want - self.energy) * min(1.0, dt * 2.6)
        if self.ripples:
            for r in self.ripples:
                r[2] += (250.0 + 160.0 * self.energy) * dt
                r[3] -= dt * 1.15
            self.ripples = [r for r in self.ripples if r[3] > 0.0]
        self._step(dt)
        self._stroke()
        # EMA, then shed or restore. A tick that misses the budget on a busy
        # boot must not keep missing it for the whole boot.
        ms = (time.perf_counter() - t0) * 1000.0
        self._frame_ms = ms if self._frame_ms <= 0 else self._frame_ms * 0.8 + ms * 0.2
        self._retune()
        return True

    def _retune(self):
        """Hold the field to its frame budget by changing how big it is."""
        n = len(self.particles)
        if self._frame_ms > _FRAME_BUDGET_MS and n > _COUNT_FLOOR:
            # Clamped at the floor: a proportional cut taken blind walks the
            # field straight past it on the last step down.
            drop = min(max(1, int(n * 0.12)), n - _COUNT_FLOOR)
            del self.particles[-drop:]
            self.count = len(self.particles)
            self._frame_ms = _FRAME_BUDGET_MS * 0.9    # re-measure before shedding again
        elif self._frame_ms < _FRAME_BUDGET_MS * 0.55 and n < self.ceiling():
            add = min(max(1, int(n * 0.08)), self.ceiling() - n)
            w, h = self.w, self.h
            v = 26.0 * self._scale
            for _ in range(add):
                x, y = random.random() * w, random.random() * h
                self.particles.append([x, y, (random.random() - 0.5) * v,
                                       (random.random() - 0.5) * v, x, y,
                                       random.random()])
            self.count = len(self.particles)
            self._frame_ms = _FRAME_BUDGET_MS * 0.9

    def ceiling(self):
        return _COUNT_CEILING

    def _step(self, dt):
        """Attraction, swirl, wander, drag, wrap -- the sketch's physics, with
        every constant scaled to the card so a small box is not a slow one."""
        k = self._scale
        ax, ay = self._attractor()
        # The vortex terms are NOT scaled to the card. Both fall off as 1/d, so
        # a 540 px box already concentrates them the way a full screen spreads
        # them out; scaling them down as well is what made the first cut of
        # this field read as a still image. Only the ceiling, the wander and
        # the wrap margin -- the terms that are plainly px/s -- follow the size.
        # Energy is a throttle on the vortex, not a second force: a quiet app
        # is the same field turning slowly, so the difference a reader sees is
        # pace and brightness rather than a change of shape.
        drive = 0.34 + 1.16 * self.energy
        attract = 620.0 * drive
        swirl = 430.0 * drive
        soften = 40.0                        # keeps the pull finite at the center
        wander = 26.0 * k
        max_sp = 1550.0 * k * (0.45 + 0.55 * self.energy)
        max_sp2 = max_sp * max_sp
        drag = 0.986 ** (dt * 60.0)
        margin = 48.0 * k
        w, h = self.w, self.h
        wl, wr = -margin, w + margin
        wt, wb = -margin, h + margin
        t = self.time
        # The cursor drags the motes it passes, so a flick across the card
        # throws a wake instead of just moving the pull point.
        wake_vx = self._pointer_vx * 2.2
        wake_vy = self._pointer_vy * 2.2
        self._pointer_vx *= 0.88 ** (dt * 60.0)
        self._pointer_vy *= 0.88 ** (dt * 60.0)
        wake_on = self._pointer is not None
        wake_r = 96.0 * k
        ripples = self.ripples

        sin, cos, sqrt = math.sin, math.cos, math.sqrt
        for p in self.particles:
            x, y = p[0], p[1]
            p[4], p[5] = x, y
            dx = ax - x
            dy = ay - y
            d = sqrt(dx * dx + dy * dy) + 1e-4
            inv = 1.0 / d
            nx, ny = dx * inv, dy * inv
            fall = attract / (d + soften)
            sw = swirl * inv * 46.0
            vx = p[2] + (nx * fall - ny * sw) * dt
            vy = p[3] + (ny * fall + nx * sw) * dt

            if wake_on:
                pull = math.exp(-d / wake_r)
                vx += wake_vx * pull
                vy += wake_vy * pull

            s = p[6]
            vx += sin(t * 1.4 + s * 12.6) * wander * dt
            vy += cos(t * 1.1 + s * 9.2) * wander * dt

            for r in ripples:
                rx = x - r[0]
                ry = y - r[1]
                rd = math.hypot(rx, ry) + 1.0
                band = abs(rd - r[2])
                if band < 26.0:
                    mag = (1.0 - band / 26.0) * r[3] * 190.0 * dt
                    vx += rx / rd * mag
                    vy += ry / rd * mag

            vx *= drag
            vy *= drag
            sp2 = vx * vx + vy * vy
            if sp2 > max_sp2:
                f = max_sp / sqrt(sp2)
                vx *= f
                vy *= f
            p[2], p[3] = vx, vy

            x += vx * dt
            y += vy * dt
            wrapped = False
            if x < wl:
                x = wr
                wrapped = True
            elif x > wr:
                x = wl
                wrapped = True
            if y < wt:
                y = wb
                wrapped = True
            elif y > wb:
                y = wt
                wrapped = True
            p[0], p[1] = x, y
            if wrapped:
                # Or the segment would be drawn right across the card.
                p[4], p[5] = x, y

    def _stroke(self):
        """Fade what is there, then add this frame's segments on top.

        The fade multiplies the buffer's alpha instead of painting the
        background color over it, so the field arrives transparent and the
        card's own surface shows through underneath.
        """
        buf = self.buf
        pr = QPainter(buf)
        pr.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        pr.fillRect(0, 0, self.w, self.h,
                    QColor(0, 0, 0, int(222 + 18 * self.energy)))
        pr.setCompositionMode(QPainter.CompositionMode.CompositionMode_Plus)
        pr.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # One list of segments per pen; drawLines takes each list in one call.
        nh, ns = _HUE_BUCKETS, _SPEED_BUCKETS
        buckets = [[[] for _ in range(ns)] for _ in range(nh)]
        max_sp = 1550.0 * self._scale * (0.45 + 0.55 * self.energy)
        sp_step = ns / max_sp
        # Hue rotates by sliding the bucket index rather than rebuilding colors.
        spin = int(self.time * 6.0)
        atan2, hypot = math.atan2, math.hypot
        inv_tau = nh / (2.0 * math.pi)
        for p in self.particles:
            vx, vy = p[2], p[3]
            hi = int((atan2(vy, vx) + math.pi) * inv_tau + spin) % nh
            si = int(hypot(vx, vy) * sp_step)
            if si >= ns:
                si = ns - 1
            buckets[hi][si].append(QLineF(p[4], p[5], p[0], p[1]))

        pens = self._pens
        for hi in range(nh):
            row = buckets[hi]
            for si in range(ns):
                seg = row[si]
                if seg:
                    pr.setPen(pens[hi][si])
                    pr.drawLines(seg)

        # The rings a burst leaves: the visible half of "a render just
        # started". Thin, short-lived, and drawn last so they read over the
        # motes they are pushing.
        if self.ripples:
            ring = QPen()
            ring.setWidthF(1.2)
            for r in self.ripples:
                col = QColor(self._ring)
                col.setAlphaF(max(0.0, min(1.0, 0.42 * r[3])))
                ring.setColor(col)
                pr.setPen(ring)
                pr.drawEllipse(QPointF(r[0], r[1]), r[2], r[2])
        pr.end()

    def image(self):
        return self.buf


class LaneSensor:
    """What the app is busy with, read off the lane budget.

    fb_limits keeps a weak set of every background child `start_lane` has
    launched -- the globe's world base warm, the satellite prewarm, the rotas'
    renders -- and knows how many may run at once. That count is the honest
    answer to "is this thing working or hung", and it is the one the field
    turns into pace.

    Looked up through sys.modules, never imported: fb_splash's whole point is
    to be on screen before the heavy half of the app loads, and fb_limits is
    part of that half. Until the launcher imports it this reads zero, which is
    correct -- nothing has started yet.
    """

    def __init__(self):
        self.running = 0
        self.slots = 1
        self.waiting = 0

    def read(self):
        """Sample the budget. Returns True if a NEW lane has appeared since the
        last read, which is the caller's cue to fire a burst."""
        mod = sys.modules.get("fb_limits")
        if mod is None:
            return False
        was = self.running
        try:
            self.running = int(mod.lanes_running())
            self.slots = max(1, int(mod.lane_slots()))
            # Rotas that asked for a turn and were told to wait. They are not
            # burning CPU, but the app is plainly loaded, so they count toward
            # the pace -- just not as much as a render actually running.
            self.waiting = len(getattr(mod, "_WAITING", ()) or ())
        except Exception:
            return False
        return self.running > was

    def energy(self):
        """The budget as a number between an idle drift and a full field."""
        if sys.modules.get("fb_limits") is None:
            return _ENERGY_FREE
        busy = self.running / float(self.slots)
        queued = min(self.waiting, 3) * 0.08
        return max(_ENERGY_IDLE, min(1.0, _ENERGY_IDLE + busy * 0.88 + queued))


class FieldDriver:
    """Ticks a BootField off a QTimer, and tells a widget to repaint.

    Separate from the field so the physics can be exercised without a timer,
    and so the widget owns nothing but a paintEvent. The timer is an ordinary
    Qt timer, which means it fires inside the nested event loop Boot.wait()
    runs -- that is the whole reason the field animates during a boot.
    """

    def __init__(self, field, widget, fps=30, sensor=None):
        self.field = field
        self.widget = widget
        # What the field is a reading OF. None leaves it running free.
        self.sensor = sensor
        self._last = time.perf_counter()
        self._sensed = 0.0
        self._timer = QTimer(widget)
        self._timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._timer.setInterval(max(16, int(1000 / max(1, fps))))
        self._timer.timeout.connect(self._tick)

    def start(self):
        self._last = time.perf_counter()
        self._timer.start()

    def stop(self):
        self._timer.stop()

    def _tick(self):
        now = time.perf_counter()
        dt = now - self._last
        self._last = now
        # The budget is sampled on its own clock, not every frame: reading it
        # walks a weak set of QProcess handles, and four times a second is far
        # finer than lanes actually come and go.
        if self.sensor is not None and now - self._sensed > 0.25:
            self._sensed = now
            try:
                if self.sensor.read():
                    self.field.burst()
                self.field.set_energy(self.sensor.energy())
            except Exception:
                self.sensor = None      # a sensor that throws is a sensor gone
        try:
            if self.field.tick(dt):
                self.widget.update()
        except Exception:
            self.stop()          # a backdrop is never worth taking the boot down


def attach(widget, cyan="#1FC4E8", accent="#3E37B3", fps=30, sensor=True):
    """Give `widget` a field sized to it, already running. None if unavailable.

    The caller still owns the painting: `driver.field.image()` is the buffer to
    blit, and the caller decides what it is clipped to and how far it is turned
    down behind the text.
    """
    if not enabled():
        return None
    try:
        field = BootField(cyan=cyan, accent=accent)
        dpr = 1.0
        try:
            dpr = float(widget.devicePixelRatioF())
        except Exception:
            pass
        field.resize(max(1, widget.width()), max(1, widget.height()), dpr)
        driver = FieldDriver(field, widget, fps=fps,
                             sensor=LaneSensor() if sensor else None)
        driver.start()
        return driver
    except Exception:
        return None
