"""The NEXRAD pane's cross-section tool (fb_nexrad_xsect_gui): the line
drawn on the pane, where it lands on the ground, the lane it starts and the
window that shows the slice. No lane actually runs here.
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
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt6.QtCore import QPointF, Qt                            # noqa: E402
from PyQt6.QtGui import QColor, QPixmap                         # noqa: E402
from PyQt6.QtTest import QTest                                  # noqa: E402
from PyQt6.QtWidgets import QApplication                        # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

import fb_nexrad_xsect_gui as X                                 # noqa: E402

SITE = (36.175, -95.564)
# 1000 x 1000 px frame, the radar at its center, a km a pixel, y down.
GEO = {"proj4": f"+proj=aeqd +lat_0={SITE[0]} +lon_0={SITE[1]} "
                "+datum=WGS84 +units=m",
       "a": [500.0, 0.001, 500.0, -0.001]}


def test_a_line_on_the_frame_lands_on_the_ground():
    a, b = X.line_to_latlon(GEO, 1000, 1000, (0.5, 0.5), (0.6, 0.4))
    assert a == (round(SITE[0], 4), round(SITE[1], 4))
    # 100 km east and 100 km north of the radar
    assert 36.9 < b[0] < 37.1 and -94.5 < b[1] < -94.3
    assert X.line_to_latlon(None, 1000, 1000, (0, 0), (1, 1)) is None
    assert X.line_to_latlon({"proj4": "x"}, 1000, 1000, (0, 0), (1, 1)) is None


def test_the_lane_argv_and_its_lines():
    args = X.lane_args("rn.py", "KINX", "SRV", (36.5, -96.4), (36.8, -95.8),
                       "2024-05-07T02:55:00+00:00", "240/35")
    assert args[:4] == ["rn.py", "KINX", "SRV", "--xsect"]
    assert args[4] == "36.5000,-96.4000,36.8000,-95.8000"
    assert args[args.index("--at") + 1].startswith("2024-05-07T02:55")
    assert args[args.index("--motion") + 1] == "240/35"
    assert "--motion" not in X.lane_args("rn.py", "KINX", "REF", (0, 0),
                                         (1, 1), None, "240/35")
    assert X.parse_line("XSECT_FRAME 2024-05-07T02:52:45 /tmp/a b.png") == (
        "frame", ("2024-05-07T02:52:45", "/tmp/a b.png"))
    assert X.parse_line("XSECT_ERROR no volume") == ("error", "no volume")
    assert X.parse_line("XSECT_NOTE slicing") == ("note", "slicing")
    assert X.parse_line("PANEL_FRAME x y") is None


def test_the_window_starts_a_lane_and_reslices_on_a_new_moment(tmp_path):
    started = []
    win = X.XsectWindow(script="rn.py",
                        start_lane=lambda p, prog, args: started.append(args),
                        motion_fn=lambda: "bunkers")
    win.request("KINX", (36.5, -96.4), (36.8, -95.8), "2024-05-07T02:55:00",
                moment="DV")
    assert started[-1][2] == "DV" and win.current_moment() == "DV"
    win.moment.setCurrentIndex(win.moment.findData("SRV"))
    assert started[-1][2] == "SRV"
    assert started[-1][started[-1].index("--motion") + 1] == "bunkers"
    assert len(started) == 2
    # an error before any picture says why in the picture
    win.take(("error", "no Level II volume for KINX at that time"))
    assert "no Level II" in win.picture.text()
    assert not win.save_btn.isEnabled()
    png = tmp_path / "xs.png"
    pm = QPixmap(40, 20)
    pm.fill(QColor("red"))
    pm.save(str(png))
    win.take(("frame", ("2024-05-07T02:52:45", str(png))))
    assert win.save_btn.isEnabled()
    closed = []
    win.on_closed = lambda: closed.append(1)
    win.close()
    assert closed


def test_the_pane_draws_the_line_while_armed_and_only_then():
    import frostbyte_gui as G
    img = G.ZoomPanImage()
    img.resize(400, 400)
    pm = QPixmap(400, 400)
    pm.fill(QColor("black"))
    img.set_frame(pm)
    got = []
    img.arm_line(lambda a, b: got.append((a, b)))
    assert img.on_line is not None
    # a click is not a line: nothing drawn, still armed
    QTest.mouseClick(img, Qt.MouseButton.LeftButton,
                     pos=QPointF(200, 200).toPoint())
    assert got == [] and img.on_line is not None and img._line is None
    QTest.mousePress(img, Qt.MouseButton.LeftButton,
                     pos=QPointF(100, 200).toPoint())
    QTest.mouseMove(img, QPointF(300, 100).toPoint())
    QTest.mouseRelease(img, Qt.MouseButton.LeftButton,
                       pos=QPointF(300, 100).toPoint())
    assert len(got) == 1
    (ax, ay), (bx, by) = got[0]
    assert abs(ax - 0.25) < 0.01 and abs(ay - 0.5) < 0.01
    assert abs(bx - 0.75) < 0.01 and abs(by - 0.25) < 0.01
    # one line per arming, and it stays drawn until taken off
    assert img.on_line is None and img._line is not None
    img.grab()                                   # paints the line
    img.set_line(None)
    assert img._line is None


def test_the_strip_carries_the_tool():
    from fb_nexrad_tools_gui import TOOLS, NexradToolStrip
    assert [t[0] for t in TOOLS][-1] == "xsect"
    strip = NexradToolStrip()
    fired = []
    strip.on_tool = lambda name, btn: fired.append(name)
    strip.buttons["xsect"].click()
    assert fired == ["xsect"]
