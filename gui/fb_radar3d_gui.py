"""fb_radar3d_gui.py -- the Radar rail's 3D volume window.

A window off the NEXRAD rail's "🧊 3D Volume" button. It shows the page
engine/nexrad_vol3d.py bakes: the newest complete Level II volume at the
rail's site, gridded into voxels and turned in WebGL2
(gui_web/radar_volume.html). The window's own bar picks the moment and the box
size and asks for the newest volume; everything else -- the look, threshold,
stretch, cutaway, map -- lives in the page and costs no Python.

The gridding runs as a lane (fb_limits.start_lane: one core, background
priority), never in the GUI process. A pick that lands on a page already
baked for the same volume opens it at once; the lane only works when there
is a newer volume or a new moment/size to grid.

The launcher hands over its web-view maker and lane starter rather than this
module importing frostbyte_gui (importing the launcher from inside the app
loads a second one), and GUI tests hand stand-ins for both.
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
import sys

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                             QPushButton, QStackedLayout, QVBoxLayout,
                             QWidget)

# The window's pickers. Mirrors of nexrad_vol3d.MOMENTS / RADII /
# DEFAULT_RADIUS, kept here so opening the window never imports numpy's
# half of the engine; engine/test_nexrad_vol3d pins the two together.
MOMENTS = (("REF", "Reflectivity"), ("VEL", "Radial Velocity"),
           ("SW", "Spectrum Width"), ("ZDR", "Differential Reflectivity"),
           ("RHO", "Correlation Coefficient"),
           ("KDP", "Specific Differential Phase"),
           ("PHI", "Differential Phase"))
RADII = (60, 100, 150, 230)
DEFAULT_RADIUS = 150
SCRIPT = os.path.join("engine", "nexrad_vol3d.py")

# Level III product letters -> the Level II moment they are a picture of, so
# the window opens on what the pane is showing: N0B -> REF, N0G -> VEL...
_L3_FAMILY = {"B": "REF", "Q": "REF", "Z": "REF", "R": "REF",
              "G": "VEL", "U": "VEL", "V": "VEL", "S": "VEL",
              "X": "ZDR", "C": "RHO", "K": "KDP"}


def moment_for(code):
    """The 3D moment for a pane code: a Level II code's own moment, a Level
    III base product's family, else reflectivity."""
    c = str(code or "").strip().upper()
    if c.startswith("L2"):
        m = c[2:].split("@", 1)[0]
        if m in ("DV", "SRV"):          # nexrad_l2's velocity analyses
            return "VEL"
        return m if m in dict(MOMENTS) else "REF"
    if len(c) == 3 and c[0] == "N" and c[1] in "0123":
        return _L3_FAMILY.get(c[2], "REF")
    return "REF"


def lane_args(script, icao, moment, radius):
    return [script, icao.upper(), "--moment", moment,
            "--radius", str(int(radius))]


class Radar3DWindow(QDialog):
    """The 3D volume at one site. `view_factory()` -> (view, page) makes the
    web view (the launcher's make_web_view); `start_lane(proc, program,
    args)` starts the gridding process (fb_limits.start_lane)."""

    def __init__(self, icao, moment="REF", parent=None, view_factory=None,
                 start_lane=None, root=None):
        super().__init__(parent)
        # A real top-level window (minimize, maximize, its own taskbar entry),
        # like HtmlWindow: it is read beside the pane, not dismissed.
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowMinimizeButtonHint
                            | Qt.WindowType.WindowMaximizeButtonHint
                            | Qt.WindowType.WindowCloseButtonHint)
        self.resize(1280, 860)
        self._start_lane = start_lane
        self._root = root or _fb_sources.ROOT
        self._proc = None
        self._buf = ""
        self._page_path = None
        self._icao = str(icao or "").upper()

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        bar = QHBoxLayout()
        bar.setContentsMargins(8, 5, 8, 5)
        bar.setSpacing(6)
        self.site_label = QLabel()
        self.site_label.setStyleSheet("font-weight:bold; color:#00BFFF;")
        bar.addWidget(self.site_label)
        self.moment_box = QComboBox()
        for m, title in MOMENTS:
            self.moment_box.addItem(title, m)
        self.moment_box.setToolTip("Which Level II moment to grid.")
        bar.addWidget(self.moment_box)
        self.radius_box = QComboBox()
        for r in RADII:
            self.radius_box.addItem(f"{2 * r} km box", r)
        self.radius_box.setToolTip(
            "How much ground the volume covers around the radar. The voxel "
            "count is capped, so a smaller box is a finer one: 120 km runs "
            "about 0.5 km columns, 460 km about 2 km.")
        bar.addWidget(self.radius_box)
        self.refresh_btn = QPushButton("↻ Newest volume")
        self.refresh_btn.setToolTip(
            "Grid the newest complete volume scan (one every 4-10 minutes). "
            "A volume already gridded opens at once.")
        self.refresh_btn.clicked.connect(self.load)
        bar.addWidget(self.refresh_btn)
        self.status = QLabel()
        self.status.setStyleSheet("color:#8fa8bd;")
        bar.addWidget(self.status, 1)
        v.addLayout(bar)

        host = QWidget()
        self._stack = QStackedLayout(host)
        self.placeholder = QLabel("Fetching the volume…")
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setWordWrap(True)
        self.placeholder.setStyleSheet(
            "background:#0b0f14; color:#8fa8bd; font-size:14px; padding:40px;")
        self._stack.addWidget(self.placeholder)
        self.view, self._page = (view_factory() if view_factory
                                 else (None, None))
        if self.view is not None:
            self._stack.addWidget(self.view)
        v.addWidget(host, 1)

        self.set_moment(moment)
        self.set_radius(DEFAULT_RADIUS)
        self.moment_box.currentIndexChanged.connect(lambda _i: self.load())
        self.radius_box.currentIndexChanged.connect(lambda _i: self.load())
        self._title()

    # -- state -------------------------------------------------------------
    def icao(self):
        return self._icao

    def moment(self):
        return self.moment_box.currentData()

    def radius(self):
        return int(self.radius_box.currentData())

    def set_moment(self, moment):
        i = self.moment_box.findData(str(moment or "REF").upper())
        self.moment_box.blockSignals(True)
        self.moment_box.setCurrentIndex(max(0, i))
        self.moment_box.blockSignals(False)

    def set_radius(self, radius):
        i = self.radius_box.findData(int(radius))
        self.radius_box.blockSignals(True)
        self.radius_box.setCurrentIndex(max(0, i))
        self.radius_box.blockSignals(False)

    def set_site(self, icao, moment=None):
        """Point the window at another site (and moment) and load it."""
        self._icao = str(icao or "").upper()
        if moment:
            self.set_moment(moment)
        self._title()
        self.load()

    def _title(self):
        self.site_label.setText(self._icao)
        self.setWindowTitle(f"FrostByte — 3D Radar Volume — {self._icao}")

    # -- the lane ----------------------------------------------------------
    def load(self):
        """Grid (or reopen) the newest volume for the current picks."""
        self.stop()
        if not self._icao:
            return
        self._say("listing volumes…")
        if self._page_path is None:
            self.placeholder.setText(
                f"Fetching the newest {self._icao} Level II volume…")
            self._stack.setCurrentWidget(self.placeholder)
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(self._on_output)
        proc.finished.connect(self._on_finished)
        self._proc = proc
        self._buf = ""
        args = lane_args(os.path.join(self._root, SCRIPT), self._icao,
                         self.moment(), self.radius())
        if self._start_lane is not None:
            self._start_lane(proc, sys.executable, args)
        else:
            proc.start(sys.executable, args)

    def stop(self):
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            proc.readyReadStandardOutput.disconnect()
            proc.finished.disconnect()
        except Exception:                                # noqa: BLE001
            pass
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()

    def busy(self):
        return self._proc is not None

    def _on_output(self):
        proc = self._proc
        if proc is None:
            return
        try:
            self._buf += bytes(proc.readAllStandardOutput()).decode(
                "utf-8", "replace")
        except Exception:                                # noqa: BLE001
            return
        while "\n" in self._buf:
            line, self._buf = self._buf.split("\n", 1)
            self.take_line(line.strip())

    def take_line(self, line):
        """One line of the lane's talk (public: tests feed it lines)."""
        if line.startswith("VOL3D_STEP "):
            self._say(line[len("VOL3D_STEP "):] + "…")
        elif line.startswith("VOL3D_PAGE "):
            self.show_page(line[len("VOL3D_PAGE "):].strip())
        elif line.startswith("VOL3D_ERROR "):
            why = line[len("VOL3D_ERROR "):].strip()
            self._say("⚠ " + why)
            if self._page_path is None:
                self.placeholder.setText(
                    f"No 3D volume for {self._icao}: {why}")

    def _on_finished(self, code=0, _status=None):
        proc, self._proc = self._proc, None
        if proc is not None and code and self.status.text().endswith("…"):
            self._say("⚠ the gridding process stopped (exit "
                      f"{code}) before it finished")

    def show_page(self, path):
        self._page_path = path
        name = os.path.basename(path)
        stamp = name[4:19] if len(name) >= 19 else ""
        when = (f"{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z"
                if len(stamp) == 15 else "")
        self._say(f"volume {when}" if when else "")
        if self.view is None:
            import webbrowser
            webbrowser.open("file://" + os.path.abspath(path))
            return
        self.view.setUrl(QUrl.fromLocalFile(os.path.abspath(path)))
        self._stack.setCurrentWidget(self.view)

    def page_path(self):
        return self._page_path

    def _say(self, text):
        self.status.setText(text)

    def closeEvent(self, e):
        self.stop()
        super().closeEvent(e)
