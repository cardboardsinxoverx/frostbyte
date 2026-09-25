"""fb_nexrad_xsect_gui.py — the NEXRAD pane's vertical cross-section.

The ⟋ side button arms a line on the main pane; the line the reader drags
across the scan is turned into two points on the ground (the frame's `geo`,
the same placement the live GLM flashes use), and a lane of
`radar_nexrad.py --xsect` slices the Level II volume behind the scan on
screen along it (nexrad_l2_analysis.cross_section). XsectWindow shows the
slice and re-slices the same line in another moment on request.

The lane speaks XSECT_NOTE / XSECT_FRAME <valid> <path> / XSECT_ERROR <why>.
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
import shutil
import sys

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (QComboBox, QDialog, QHBoxLayout, QLabel,
                             QPushButton, QSizePolicy, QVBoxLayout)

# What the moment picker offers, in the order GR lists them.
MOMENTS = (("REF", "Reflectivity"), ("DV", "Velocity (dealiased)"),
           ("SRV", "Storm-relative velocity"), ("VEL", "Velocity (raw)"),
           ("SW", "Spectrum width"), ("ZDR", "Differential reflectivity"),
           ("RHO", "Correlation coefficient"),
           ("KDP", "Specific differential phase"))


def line_to_latlon(geo, frame_w, frame_h, a, b):
    """The line from frame point `a` to `b` (0..1 of the frame) as two
    (lat, lon), by the frame's geo (radar_nexrad._frame_geo: its projection,
    and the affine from its meters to frame pixels). None without a geo."""
    if not geo or not geo.get("proj4") or not geo.get("a"):
        return None
    from pyproj import Proj
    a0, a1, a2, a3 = (float(v) for v in geo["a"])
    if not a1 or not a3:
        return None
    proj = Proj(geo["proj4"])
    out = []
    for fx, fy in (a, b):
        x = (fx * frame_w - a0) / a1
        y = (fy * frame_h - a2) / a3
        lon, lat = proj(x, y, inverse=True)
        out.append((round(float(lat), 4), round(float(lon), 4)))
    return tuple(out)


def lane_args(script, icao, moment, a, b, at_iso=None, motion=None):
    args = [script, icao, moment, "--xsect",
            f"{a[0]:.4f},{a[1]:.4f},{b[0]:.4f},{b[1]:.4f}"]
    if at_iso:
        args += ["--at", at_iso]
    if moment == "SRV" and motion:
        args += ["--motion", motion]
    return args


def parse_line(line):
    """('note'|'frame'|'error', payload) for one lane line, else None.
    A frame's payload is (valid iso, path)."""
    line = line.strip()
    if line.startswith("XSECT_FRAME "):
        parts = line.split(" ", 2)
        if len(parts) == 3:
            return "frame", (parts[1], parts[2])
    elif line.startswith("XSECT_ERROR "):
        return "error", line[len("XSECT_ERROR "):].strip()
    elif line.startswith("XSECT_NOTE "):
        return "note", line[len("XSECT_NOTE "):].strip()
    return None


class XsectWindow(QDialog):
    """One cross-section at a time: the line, the time it was drawn at, the
    moment. `start_lane(proc, program, args)` starts the slicing process
    (fb_limits.start_lane); `script` is radar_nexrad.py's path; `motion_fn()`
    gives SRV's --motion."""

    def __init__(self, parent=None, script="", start_lane=None,
                 motion_fn=None):
        super().__init__(parent)
        self.setWindowTitle("Cross-section")
        self.resize(1000, 540)
        self._script = script
        self._start_lane = start_lane
        self._motion_fn = motion_fn
        self._proc = None
        self._buf = ""
        self._req = None                 # (icao, a, b, at_iso)
        self._path = None
        self.on_closed = None            # the viewer takes its line off
        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.head = QLabel("")
        self.head.setStyleSheet("font-weight:bold;")
        top.addWidget(self.head, 1)
        self.moment = QComboBox()
        for key, title in MOMENTS:
            self.moment.addItem(title, key)
        self.moment.setToolTip("Slice the same line in another moment")
        self.moment.currentIndexChanged.connect(self._reslice)
        top.addWidget(self.moment)
        self.save_btn = QPushButton("💾 Save")
        self.save_btn.setToolTip("Save this cross-section as a PNG under "
                                 "output/nexrad/<day>/")
        self.save_btn.clicked.connect(self._save)
        self.save_btn.setEnabled(False)
        top.addWidget(self.save_btn)
        v.addLayout(top)
        self.picture = QLabel()
        self.picture.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.picture.setSizePolicy(QSizePolicy.Policy.Ignored,
                                   QSizePolicy.Policy.Ignored)
        self.picture.setStyleSheet("background:#0b1016; color:#00BFFF;")
        v.addWidget(self.picture, 1)
        self.status = QLabel("")
        self.status.setStyleSheet("color:#8fa3b3;")
        v.addWidget(self.status)
        self._pix = None

    # -- requests ----------------------------------------------------------
    def request(self, icao, a, b, at_iso=None, moment="REF"):
        """Slice from a to b (lat, lon) at the scan valid `at_iso`."""
        self._req = (icao, a, b, at_iso)
        i = max(0, self.moment.findData(moment))
        if i != self.moment.currentIndex():
            self.moment.blockSignals(True)
            self.moment.setCurrentIndex(i)
            self.moment.blockSignals(False)
        self._run()

    def current_moment(self):
        return self.moment.currentData() or "REF"

    def _reslice(self, _i=None):
        if self._req is not None:
            self._run()

    def _run(self):
        self.stop()
        icao, a, b, at_iso = self._req
        moment = self.current_moment()
        motion = self._motion_fn() if callable(self._motion_fn) else None
        self.head.setText(f"{icao}  ·  {a[0]:.2f}, {a[1]:.2f} → "
                          f"{b[0]:.2f}, {b[1]:.2f}")
        self._say(f"slicing the volume in {self.moment.currentText()}…")
        self.save_btn.setEnabled(False)
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.readyReadStandardOutput.connect(self._read)
        proc.finished.connect(self._finished)
        self._proc = proc
        self._buf = ""
        args = lane_args(self._script, icao, moment, a, b, at_iso, motion)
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

    # -- the lane's lines --------------------------------------------------
    def _read(self):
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
            self.take(parse_line(line))

    def take(self, got):
        """One parsed lane line (parse_line) onto the window."""
        if got is None:
            return
        kind, payload = got
        if kind == "note":
            self._say(payload)
        elif kind == "error":
            self._say(payload, error=True)
            if self._pix is None:
                self.picture.setText(payload)
        elif kind == "frame":
            _valid, path = payload
            pix = QPixmap(path)
            if pix.isNull():
                self._say("the cross-section came back unreadable",
                          error=True)
                return
            self._pix = pix
            self._path = path
            self._fit()
            self.save_btn.setEnabled(True)
            self._say("⟋ on the pane and another line for a new slice; "
                      "the moment picker re-slices this one")

    def _finished(self, *_a):
        self._read()
        self._proc = None

    def _say(self, text, error=False):
        self.status.setStyleSheet(
            "color:#e0463c;" if error else "color:#8fa3b3;")
        self.status.setText(text)

    # -- picture -----------------------------------------------------------
    def _fit(self):
        if self._pix is None:
            return
        self.picture.setPixmap(self._pix.scaled(
            self.picture.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._fit()

    def _save(self):
        if not self._path or not os.path.exists(self._path):
            return
        try:
            import fb_paths
            d = fb_paths.output_dir("nexrad")
            out = os.path.join(d, "xsect_" + os.path.basename(self._path))
            shutil.copyfile(self._path, out)
            self._say(f"saved {out}")
        except Exception as e:                           # noqa: BLE001
            self._say(f"not saved ({e})", error=True)

    def closeEvent(self, ev):
        self.stop()
        if callable(self.on_closed):
            try:
                self.on_closed()
            except Exception:                            # noqa: BLE001
                pass
        super().closeEvent(ev)

    def done(self, r):
        self.stop()
        if callable(self.on_closed):
            try:
                self.on_closed()
            except Exception:                            # noqa: BLE001
                pass
        super().done(r)
