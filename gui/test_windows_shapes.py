"""Windows-shaped input through the GUI's child-process readers, on Linux.

Most users run the .exe and nobody on the project can run it, so a Windows-only
break is found by a user's error dialog. Several of the ones found so far were
visible on Linux with the right input -- this file feeds that input.

LINE ENDINGS. A Python child on Windows writes "\\r\\n" to a text-mode
stdout, and QProcess hands the parent the raw bytes. Every reader below splits
the narration into lines and acts on markers with a path or a number at the
end: a reader that splits on "\\n" and forgets the "\\r" opens
"frame_000.png\\r", which does not exist, and the frame silently never shows.
A read can also end between the "\\r" and the "\\n", so the buffered readers
are fed that split too. Each reader is called unbound on a stand-in `self`
holding only what it touches, so no window is built.

The other Windows shape with a test already: a hard cancel that never names
signal.SIGKILL (test_job_cancel.py).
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
import types

import frostbyte_gui as G


class _Proc:
    """A QProcess that hands out queued stdout chunks, one per read."""

    def __init__(self, *chunks):
        self._chunks = [c.encode("utf-8") for c in chunks]

    def readAllStandardOutput(self):
        return self._chunks.pop(0) if self._chunks else b""


# --- NEXRAD panel lane ---------------------------------------------------------

class _Viewer:
    def __init__(self):
        self.frames, self.notes, self.finished = [], [], False

    def add_frame(self, when, path):
        self.add_frames([(when, path)])

    def add_frames(self, frames):
        self.frames.extend(frames)

    def set_status(self, text):
        self.notes.append(text)

    def finish(self):
        self.finished = True


def test_nexrad_panel_reader_takes_crlf_lines_split_anywhere():
    viewer = _Viewer()
    proc = _Proc("PANEL_NOTE fetching KTLX\r\nPANEL_FRAME 2026-09-17T01:02Z /c/n/f0.png\r",
                 "\nPANEL_FRAME 2026-09-17T01:07Z /c/n/f1.png\r\nPANEL_DO",
                 "NE\r\n")
    me = types.SimpleNamespace(_nexrad_proc=proc, nexrad_viewer=viewer,
                               _nexrad_buf="")
    for _ in range(3):
        G.WeatherLauncherApp._on_nexrad_panel_output(me)
    assert viewer.notes == ["fetching KTLX"]
    assert viewer.frames == [("2026-09-17T01:02Z", "/c/n/f0.png"),
                             ("2026-09-17T01:07Z", "/c/n/f1.png")]
    assert viewer.finished


# --- storm globe builder ---------------------------------------------------------

def test_storm_globe_reader_opens_pages_named_on_crlf_lines():
    shown, status = [], []
    proc = _Proc("storm globe: fetching the feeds\r\nGLOBE_READY /c/globe/storm.html\r",
                 "\nGLOBE_FULL /c/globe/storm_full.html\r\n")
    me = types.SimpleNamespace(_proc=proc, _buf="", _has_env=False,
                               SAY_PREFIX=G.StormGlobeWindow.SAY_PREFIX,
                               show_page=shown.append,
                               _set_status=status.append)
    for _ in range(2):
        G.StormGlobeWindow._on_output(me)
    assert shown == ["/c/globe/storm.html", "/c/globe/storm_full.html"]
    assert status[0] == "fetching the feeds"


# --- forecast fan lane -----------------------------------------------------------

def test_fan_reader_files_frames_announced_with_crlf(tmp_path):
    frames = []
    for i in range(2):
        png = tmp_path / f"frame_{i:03d}.png"
        png.write_bytes(b"png")
        frames.append(str(png))
    filed = []

    class _Page:
        refreshed = 0

        def refresh(self):
            _Page.refreshed += 1

    chunk = ("GFS 300 mb wind_f012_ done\r\n"
             "ANIM_RUN 2026091700\r\n"
             f"ANIM_FRAME 0 12 {frames[0]}\r\n"
             f"ANIM_FRAME 1 15 {frames[1]}\r\n")
    me = types.SimpleNamespace(
        _fan_out=[], _fan_hours=[], _fan_live={},
        _fan_spec={"key": "gfs|wind300", "fps": 8},
        model_browser=_Page(),
        _fan_register_live=lambda key, hour, path, fps=8, run="":
            filed.append((key, hour, path, run)) or True)
    G.WeatherLauncherApp._fan_read(me, _Proc(chunk))
    assert me._fan_run == "2026091700"
    assert filed == [("gfs|wind300", 12, frames[0], "2026091700"),
                     ("gfs|wind300", 15, frames[1], "2026091700")]
    assert me._fan_hours == [12]
    assert not any(line.endswith("\r") for line in me._fan_out)
    assert _Page.refreshed == 1
