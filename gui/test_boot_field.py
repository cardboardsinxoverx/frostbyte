"""fb_boot_field: the particle field behind the boot window.

Three things are worth pinning here, and none of them is what the field looks
like. It has to stay inside its frame budget on a machine that is busy
importing the plotting stack; it has to be droppable, because fb_splash's
contract is that nothing in it is load-bearing; and it must not draw the
segment that a wrapped particle would otherwise leave clean across the card.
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
import pytest

from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QApplication, QWidget

import fb_boot_field as F

# The suite's convention: one QApplication for the module, built at import and
# before the first widget (see test_mapwin.py on why it is not a fixture).
app = QApplication.instance() or QApplication(["frostbyte-tests"])


@pytest.fixture
def field():
    f = F.BootField()
    f.resize(540, 250)
    return f


def test_the_field_seeds_itself_to_the_card_and_paints_something(field):
    assert len(field.particles) == field.count
    assert field.image().size().width() == 540
    for p in field.particles:
        assert 0 <= p[0] <= 540 and 0 <= p[1] <= 250
    # A transparent buffer with nothing drawn into it stays transparent; one
    # tick has to put pixels in it.
    assert _lit(field.image()) == 0
    for _ in range(20):
        field.tick(1 / 30.0)
    assert _lit(field.image()) > 0


def test_a_frame_that_misses_the_budget_sheds_particles_until_it_fits(field):
    start = len(field.particles)
    # Nothing here measures a real frame: the EMA is the input to the rule.
    for _ in range(12):
        field._frame_ms = F._FRAME_BUDGET_MS * 3
        field._retune()
    assert len(field.particles) < start
    assert len(field.particles) >= F._COUNT_FLOOR
    # and the floor holds however long the machine stays slow
    for _ in range(200):
        field._frame_ms = F._FRAME_BUDGET_MS * 3
        field._retune()
    assert len(field.particles) == F._COUNT_FLOOR
    # a machine that gets its breath back grows the field again, to the ceiling
    for _ in range(400):
        field._frame_ms = F._FRAME_BUDGET_MS * 0.1
        field._retune()
    assert len(field.particles) == field.ceiling()


def test_a_wrapped_particle_does_not_streak_across_the_card(field):
    """px/py is where the segment starts. A particle that left the right edge
    and came back on the left has to carry its start point with it, or the
    frame gets a bright line straight through the middle of the window."""
    p = field.particles[0]
    field.particles = [p]
    p[0], p[1] = 538.0, 120.0          # against the right edge
    p[2], p[3] = 4000.0, 0.0           # and leaving as fast as the clamp allows
    for _ in range(10):
        field._step(1 / 30.0)
        if p[0] < 100:
            break
    else:
        pytest.fail("the particle never left the right edge")
    assert abs(p[4] - p[0]) < 1e-6 and abs(p[5] - p[1]) < 1e-6


def test_the_pointer_takes_the_attractor_over_and_gives_it_back(field):
    drift = field._attractor()
    field.stir(40.0, 40.0)
    assert field._attractor() == (40.0, 40.0)
    field.release()
    assert field._attractor() == drift


def test_the_kill_switch_and_the_missing_module_both_end_the_same_way(monkeypatch):
    """FB_BOOT_FIELD=0 is the user's off switch; an fb_boot_field that is not
    there at all is the packaging one. fb_splash has to open either way."""
    monkeypatch.setenv("FB_BOOT_FIELD", "0")
    assert F.enabled() is False
    w = QWidget()
    w.resize(540, 250)
    assert F.attach(w) is None
    monkeypatch.setenv("FB_BOOT_FIELD", "1")
    assert F.enabled() is True


def test_the_card_paints_its_own_fill_and_border_with_no_field():
    """The style sheet no longer carries the card's background. Without a
    field the card has to come out as what the style sheet used to draw:
    surface inside, a two-pixel accent edge, rounded corners."""
    import fb_splash
    card = fb_splash._BootCard("#1C1F28", "#3E37B3")
    card.resize(200, 100)
    img = card.grab().toImage()
    assert QColor(img.pixel(100, 50)).name() == "#1c1f28"      # the fill
    edge = QColor(img.pixel(100, 1)).name()
    assert edge == "#3e37b3", edge                             # the border
    assert card._driver is None


def _lit(img):
    """How many pixels the field has put down (the buffer arrives clear)."""
    n = 0
    for y in range(0, img.height(), 4):
        for x in range(0, img.width(), 4):
            if img.pixel(x, y) >> 24:
                n += 1
    return n


# --- the field as an instrument -------------------------------------------

def _fake_limits(running=0, slots=3, waiting=()):
    """A stand-in fb_limits, so a test never has to really start a render."""
    import sys
    import types
    mod = types.ModuleType("fb_limits")
    mod.lanes_running = lambda: running
    mod.lane_slots = lambda: slots
    mod._WAITING = {w: (0, 0) for w in waiting}
    sys.modules["fb_limits"] = mod
    return mod


def test_the_field_reads_the_lane_budget_and_sees_a_new_lane_arrive(monkeypatch):
    """The pace is not decoration on a timer: it is how many background
    renders are alive out of how many may be."""
    import sys
    monkeypatch.delitem(sys.modules, "fb_limits", raising=False)
    s = F.LaneSensor()
    # Nothing has imported fb_limits yet -- the launcher's heavy half has not
    # loaded. A field that cannot see the lanes runs free rather than dead.
    assert s.read() is False
    assert s.energy() == F._ENERGY_FREE

    _fake_limits(running=0, slots=3)
    monkeypatch.setitem(sys.modules, "fb_limits", sys.modules["fb_limits"])
    assert s.read() is False                       # nothing started
    assert s.energy() == pytest.approx(F._ENERGY_IDLE)

    _fake_limits(running=1, slots=3)
    monkeypatch.setitem(sys.modules, "fb_limits", sys.modules["fb_limits"])
    assert s.read() is True                        # ...and now one has
    idle, one = F._ENERGY_IDLE, s.energy()
    assert one > idle

    _fake_limits(running=3, slots=3, waiting=("fan rota", "analysis rota"))
    monkeypatch.setitem(sys.modules, "fb_limits", sys.modules["fb_limits"])
    assert s.read() is True
    assert s.energy() == 1.0                       # every slot taken
    monkeypatch.delitem(sys.modules, "fb_limits", raising=False)


def test_energy_is_a_throttle_on_the_same_vortex_not_a_second_force(field):
    """A quiet app and a busy one have to be the same picture at two speeds,
    or the backdrop stops being readable as one thing."""
    def settle(energy):
        field.energy = field._energy_want = energy
        field.seed()
        for _ in range(60):
            field.tick(1 / 30.0)
        import math
        return sum(math.hypot(p[2], p[3]) for p in field.particles) / len(field.particles)

    calm = settle(F._ENERGY_IDLE)
    busy = settle(1.0)
    assert busy > calm * 1.5, (calm, busy)


def test_a_burst_throws_a_ring_and_the_ring_ages_out(field):
    field.burst(270.0, 125.0)
    assert len(field.ripples) == 1
    for _ in range(90):                            # three seconds
        field.tick(1 / 30.0)
    assert field.ripples == []
    # and the rings never pile up, however many lanes start at once
    for _ in range(12):
        field.burst()
    assert len(field.ripples) <= 4


def test_the_boot_box_spells_the_wordmark_the_way_the_app_does():
    """Evan, 2026-09-20: the splash has to carry the header bar's wordmark,
    not a second setting of the name. Both read frostbyte_theme.json, so the
    invariant is that they reach for the SAME two tokens."""
    import re
    import fb_splash
    gui = open(_fb_sources.source("frostbyte_gui"), encoding="utf-8").read()
    app_mark = re.search(r"QLabel#Wordmark \{\{(.+?)\}\}", gui, re.S).group(1)
    app_sub = re.search(r"QLabel#WordmarkSub \{\{(.+?)\}\}", gui, re.S).group(1)
    assert "C('text')" in app_mark and "C('cyan')" in app_sub, \
        "the header bar changed its wordmark tokens; the boot box has to follow"
    boot = open(_fb_sources.source("fb_splash"), encoding="utf-8").read()
    boot_mark = re.search(r"QLabel#BootWordmark \{\{(.+?)\}\}", boot, re.S).group(1)
    boot_sub = re.search(r"QLabel#BootWordmarkSub \{\{(.+?)\}\}", boot, re.S).group(1)
    assert "_C('text')" in boot_mark and "_C('cyan')" in boot_sub
    for block in (app_mark, app_sub, boot_mark, boot_sub):
        assert "letter-spacing: 2px" in block
    # and the box really is spelled in two pieces, not one
    win = fb_splash.BootWindow()
    from PyQt6.QtWidgets import QLabel
    names = [w.text() for w in win.findChildren(QLabel)]
    assert "FROST" in names and "BYTE" in names and "FrostByte" not in names
