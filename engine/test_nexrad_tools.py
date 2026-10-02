"""COD's side buttons on the NEXRAD pane: the answers (nexrad_tools) and the
strip that asks them (fb_nexrad_tools_gui). No wire: the feeds are faked."""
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
import zipfile
from datetime import datetime, timezone

import pytest

import nexrad_tools as nt
import radar_nexrad as rn


def test_every_menu_product_has_a_description():
    for _sec, entries in rn.PRODUCT_MENU:
        for code, _lbl in entries:
            got = nt.product_note(code)
            assert got and got[0] and len(got[1]) > 80, code


def test_cod_link_uses_cods_codes():
    assert nt.cod_link("KLOT", "N0B", 24) == (
        "https://weather.cod.edu/satrad/nexrad/?parms=LOT-N0B-1-24-100-usa-rad")
    # COD still calls Storm Total DSP; we load DTA.
    assert "-DSP-" in nt.cod_link("KVWX", "DTA", 12)


def test_no_cod_link_for_a_radar_cod_does_not_carry():
    """COD has no Kunsan or Camp Humphreys; asked for either it opens its
    Chicago page and says nothing, after the pane had already announced the
    link copied. Every other WSR-88D on the feed is on COD; no TDWR is."""
    import nexrad_sites
    assert nt.cod_link("RKJK", "N0B", 24) is None
    assert nt.cod_link("rksg", "N0B", 24) is None
    for icao in nexrad_sites.SITES:
        if icao in ("RKJK", "RKSG"):
            continue
        if nexrad_sites.is_tdwr(icao):
            assert nt.cod_link(icao, "N0B", 24) is None, icao
            continue
        link = nt.cod_link(icao, "N0B", 24)
        assert link and f"={icao[1:]}-N0B-" in link, icao


def test_radars_for_a_warning_are_the_ones_in_reach_nearest_first():
    # A box around Evansville: KVWX sits in it, KPAH/KHPX/KLVX are near.
    ring = [(-87.8, 38.0), (-87.4, 38.0), (-87.4, 38.3), (-87.8, 38.3)]
    got = nt.radars_for(ring)
    assert got[0] == "KVWX"
    assert len(got) <= nt.MAX_RADARS
    assert nt.radars_for([]) == []
    assert nt.radars_for([(-40.0, 30.0)]) == []          # mid-Atlantic


def _feature(event="Tornado Warning", hail="1.00", **params):
    par = {"AWIPSidentifier": ["TORPAH"], "maxHailSize": [hail],
           "maxWindGust": ["60 MPH"], "tornadoDetection": ["RADAR INDICATED"]}
    par.update(params)
    return {"id": "x", "geometry": {"type": "Polygon", "coordinates": [[
        [-87.8, 38.0], [-87.4, 38.0], [-87.4, 38.3], [-87.8, 38.0]]]},
        "properties": {"event": event, "areaDesc": "Vanderburgh, IN; Posey, IN",
                       "parameters": par, "senderName": "NWS Paducah KY",
                       "sent": "2026-09-17T01:00:00+00:00",
                       "expires": "2026-09-17T01:45:00+00:00",
                       "headline": "Tornado Warning issued", "description": "AT 8 PM",
                       "instruction": "TAKE COVER NOW"}}


def test_parse_warning_reads_the_cod_columns():
    w = nt.parse_warning(_feature())
    assert w["event"] == "Tornado Warning"
    assert w["tornado"] == "RADAR INDICATED"
    assert w["hail"] == "1.00 in" and w["wind"] == "60 MPH"
    assert w["office"] == "KPAH" and w["radars"][0] == "KVWX"
    assert w["issued"] == datetime(2026, 9, 17, 1, 0, tzinfo=timezone.utc)
    assert "TAKE COVER NOW" in w["text"]
    assert nt.parse_warning(_feature(event="Heat Advisory")) is None


def test_the_issuing_office_is_its_real_icao_id():
    """'Issued by' was K + the AWIPS node for every office, so a Flash Flood
    Warning from Anchorage read KAFC -- an office that does not exist -- beside
    PAHG and PAIH radar buttons. Same for Fairbanks, Juneau, Honolulu, San
    Juan, Guam and Pago Pago."""
    for awips, office in (("TORPAH", "KPAH"), ("FFWAFC", "PAFC"),
                          ("FFWAFG", "PAFG"), ("SVRAJK", "PAJK"),
                          ("FFWHFO", "PHFO"), ("FFWSJU", "TJSJ"),
                          ("FFWGUM", "PGUM"), ("FFWPPG", "NSTU")):
        got = nt.parse_warning(_feature(AWIPSidentifier=[awips]))
        assert got["office"] == office, awips
    # no AWIPS id at all: the sender's own name
    got = nt.parse_warning(_feature(AWIPSidentifier=[]))
    assert got["office"] == "NWS Paducah KY"


def test_active_warnings_sorts_tornadoes_first_and_says_when_the_feed_is_down(
        monkeypatch):
    import requests

    class _R:
        def raise_for_status(self):
            pass

        def json(self):
            return {"features": [_feature("Severe Thunderstorm Warning"),
                                 _feature("Tornado Warning")]}

    monkeypatch.setattr(requests, "get", lambda *a, **k: _R())
    assert [w["event"] for w in nt.active_warnings()] == [
        "Tornado Warning", "Severe Thunderstorm Warning"]

    def _down(*a, **k):
        raise requests.ConnectionError("no route")
    monkeypatch.setattr(requests, "get", _down)
    assert nt.active_warnings() is None


def test_radar_status_empty_is_not_down(monkeypatch):
    import requests
    import fb_nexrad_tools_gui as ntg

    class _R:
        def __init__(self, body):
            self.body = body

        def raise_for_status(self):
            pass

        def json(self):
            return self.body

    calls = []

    def _get(url, **k):
        calls.append(url)
        return _R({"@graph": []})
    monkeypatch.setattr(requests, "get", _get)
    assert nt.radar_status("KVWX") == {}
    assert calls[0].endswith("/products/types/FTM/locations/VWX")
    assert "No radar status message for KVWX" in ntg.status_text("KVWX", {})
    assert "Could not reach" in ntg.status_text("KVWX", None)


def test_save_loop_writes_a_gif_and_a_zip(tmp_path):
    from PIL import Image
    paths = []
    for i, c in enumerate(("red", "green", "blue")):
        p = tmp_path / f"f{i}.png"
        Image.new("RGB", (40, 30), c).save(p)
        paths.append(str(p))
    gif = nt.save_loop(paths, str(tmp_path / "out" / "loop.gif"), "gif", fps=5)
    with Image.open(gif) as im:
        assert im.n_frames == 3
    z = nt.save_loop(paths, str(tmp_path / "loop.zip"), "zip")
    assert sorted(zipfile.ZipFile(z).namelist()) == ["f0.png", "f1.png", "f2.png"]
    assert not os.path.exists(gif + ".part")
    with pytest.raises(ValueError):
        nt.save_loop([], str(tmp_path / "none.gif"))
    assert nt.save_name("KVWX", "N0B", 24, "gif",
                        datetime(2026, 9, 17, 0, 23)) == "kvwx_n0b_24f_20260917_0023.gif"


def _scans(tmp_path, n, size=(64, 48)):
    """`n` distinct frames: a moving block over a fixed background, so the
    writer has real deltas to crop."""
    from PIL import Image, ImageDraw
    out = []
    for i in range(n):
        im = Image.new("RGB", size, (10, 20, 40))
        d = ImageDraw.Draw(im)
        d.rectangle([4 + 3 * (i % 12), 8, 20 + 3 * (i % 12), 30],
                    fill=(230, 40 + 20 * (i % 8), 30))
        d.line([0, size[1] - 3, size[0], size[1] - 3], fill=(0, 190, 255))
        p = tmp_path / f"scan{i:03d}.png"
        im.save(p)
        out.append(str(p))
    return out


def test_the_gif_is_the_loop_frame_for_frame(tmp_path):
    """Every frame decodes to its scan on the shared palette, the newest is
    held four times as long, and it loops forever."""
    import numpy as np
    from PIL import Image, ImageSequence
    paths = _scans(tmp_path, 9)
    gif = nt.save_loop(paths, str(tmp_path / "loop.gif"), "gif", fps=5)
    with Image.open(gif) as im:
        assert im.n_frames == 9 and im.info.get("loop") == 0
        got, durations = [], []
        for f in ImageSequence.Iterator(im):
            got.append(np.asarray(f.convert("RGB")).astype(int))
            durations.append(f.info.get("duration"))
    assert durations == [200] * 8 + [800]
    for frame, p in zip(got, paths):
        src = np.asarray(Image.open(p).convert("RGB")).astype(int)
        assert np.abs(frame - src).max() <= 24


def test_the_gif_holds_one_scan_at_a_time(monkeypatch, tmp_path):
    """The whole loop used to be quantized into a list and handed to
    Pillow, which keeps its own copy of every frame until the last: ~0.56 GB
    inside the GUI process for a 200-scan save. Now at most the frame being
    written and the one before it are alive."""
    import weakref
    from PIL import Image
    live = {"now": 0, "max": 0}
    real = Image.Image.quantize

    def gone():
        live["now"] -= 1

    def counted(self, *a, **k):
        out = real(self, *a, **k)
        if k.get("palette") is not None:          # a frame, not the palette
            live["now"] += 1
            live["max"] = max(live["max"], live["now"])
            weakref.finalize(out, gone)
        return out
    monkeypatch.setattr(Image.Image, "quantize", counted)
    nt.save_loop(_scans(tmp_path, 30), str(tmp_path / "loop.gif"), "gif")
    assert live["max"] <= 2, live


needs_ffmpeg = pytest.mark.skipif(not nt.ffmpeg_exe(),
                                  reason="no ffmpeg on this machine")


@needs_ffmpeg
def test_the_mp4_is_the_loop_frame_for_frame(tmp_path):
    """Every scan is in the video in order, the newest is held, and the
    frames are the scans rather than a 256-color version of them — the whole
    reason to offer MP4 beside the GIF. Read back through ffmpeg itself: the
    encoder is the thing under test, and nothing else here decodes H.264."""
    import subprocess
    import numpy as np
    from PIL import Image
    paths = _scans(tmp_path, 9)
    out = nt.save_loop(paths, str(tmp_path / "loop.mp4"), "mp4", fps=5)
    assert out.endswith(".mp4") and os.path.getsize(out) > 0
    w, h = Image.open(paths[0]).size
    raw = subprocess.run(
        [nt.ffmpeg_exe(), "-v", "error", "-i", out, "-f", "rawvideo",
         "-pix_fmt", "rgb24", "-"],
        check=True, capture_output=True).stdout
    frames = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3).astype(int)
    # 8 scans, then the newest four times over (MP4_HOLD_FRAMES).
    assert len(frames) == 8 + nt.MP4_HOLD_FRAMES
    # Each decoded frame is nearer its OWN scan than any other: in order, and
    # the picture itself rather than a re-colored one. 4:2:0 softens the
    # edges of a block, so the match is by which scan is closest, not by a
    # tolerance a chroma edge would blow through.
    src = [np.asarray(Image.open(p).convert("RGB")).astype(int)
           for p in paths]
    for k, got in enumerate(frames[:len(paths)]):
        gaps = [np.abs(got - s).mean() for s in src]
        assert gaps.index(min(gaps)) == k, (k, gaps)
        assert gaps[k] < 8
    for held in frames[len(paths) - 1:]:
        assert np.abs(held - frames[len(paths) - 1]).max() == 0


@needs_ffmpeg
def test_the_mp4_holds_one_scan_at_a_time(monkeypatch, tmp_path):
    """The pipe exists so a 200-scan save never has more than the frame being
    written in memory — the same line the GIF writer holds. A staged folder
    of PNGs, or a list of decoded frames, would break it quietly."""
    import weakref
    from PIL import Image
    live = {"now": 0, "max": 0}
    real = Image.Image.convert

    def counted(self, *a, **k):
        out = real(self, *a, **k)
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        weakref.finalize(out, lambda: live.__setitem__("now", live["now"] - 1))
        return out
    monkeypatch.setattr(Image.Image, "convert", counted)
    nt.save_loop(_scans(tmp_path, 30), str(tmp_path / "loop.mp4"), "mp4")
    assert live["max"] <= 2, live


@needs_ffmpeg
def test_an_odd_sized_scan_still_encodes(tmp_path):
    """libx264 refuses an odd width under yuv420p outright. The scans are
    whatever COD's renderer made them, so the stream is sized down to even
    rather than the save failing on a 1-pixel column."""
    paths = _scans(tmp_path, 4, size=(65, 49))
    out = nt.save_loop(paths, str(tmp_path / "odd.mp4"), "mp4")
    assert os.path.getsize(out) > 0


def test_no_ffmpeg_is_said_before_the_encode(monkeypatch, tmp_path):
    """No encoder means no MP4; it is named as its own failure so the pane
    can print the line that fixes it, and nothing is left behind."""
    monkeypatch.setattr(nt, "ffmpeg_exe", lambda: "")
    out = tmp_path / "out" / "loop.mp4"
    with pytest.raises(nt.FFmpegMissing) as e:
        nt.save_loop(_scans(tmp_path, 3), str(out), "mp4")
    assert "imageio-ffmpeg" in nt.save_error_text(e.value)
    assert os.listdir(out.parent) == []


@needs_ffmpeg
def test_a_dead_encoder_leaves_no_part_file(monkeypatch, tmp_path):
    """ffmpeg told to write a codec it does not have dies on the first
    frames, which breaks the pipe mid-walk. Its own words come back, and the
    half-written .part goes with it."""
    real = nt.subprocess.Popen

    def bad(cmd, **kw):
        return real([c if c != "libx264" else "no_such_codec" for c in cmd],
                    **kw)
    monkeypatch.setattr(nt.subprocess, "Popen", bad)
    out = tmp_path / "out" / "loop.mp4"
    with pytest.raises(RuntimeError) as e:
        nt.save_loop(_scans(tmp_path, 6), str(out), "mp4")
    assert not isinstance(e.value, nt.FFmpegMissing)
    assert os.listdir(out.parent) == []
    assert nt.save_error_text(e.value).startswith(
        "save failed — the encoder")


def test_an_unknown_kind_is_refused(tmp_path):
    with pytest.raises(ValueError):
        nt.save_loop(_scans(tmp_path, 2), str(tmp_path / "x.webm"), "webm")


def test_a_failed_write_leaves_no_part_file(monkeypatch, tmp_path):
    """A full disk, a locked file or an encoder error used to leave a
    20-60 MB .gif.part in the reader's output folder, with nothing to sweep
    it. The status line said the OS's own words."""
    import errno
    paths = _scans(tmp_path, 10)
    out = tmp_path / "out" / "loop.gif"

    def full(src, dst):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(nt.os, "replace", full)
    for kind in ("gif", "zip"):
        with pytest.raises(OSError) as e:
            nt.save_loop(paths, str(out.with_suffix("." + kind)), kind)
        assert os.listdir(out.parent) == [], kind
        assert nt.save_error_text(e.value) == "save failed — the disk is full"
    monkeypatch.undo()

    # a scan that cannot be read partway through the loop (not one of the
    # four the palette is sampled from, so the GIF is already being written)
    (tmp_path / "scan004.png").write_bytes(b"not a png")
    with pytest.raises(Exception):
        nt.save_loop(paths, str(out), "gif")
    assert os.listdir(out.parent) == []


def test_a_locked_target_takes_the_next_free_name(monkeypatch, tmp_path):
    """Saving twice before a new scan lands gives the same name, and on
    Windows a GIF still open in a viewer (or being uploaded by OneDrive)
    refuses the rename. The loop lands beside it instead of failing."""
    paths = _scans(tmp_path, 3)
    out = str(tmp_path / "kvwx_n0b_3f_20260917_0023.gif")
    real = os.replace
    locked = {out}

    def replace(src, dst):
        if dst in locked:
            raise PermissionError(13, "The process cannot access the file "
                                      "because it is being used by another "
                                      "process")
        return real(src, dst)
    monkeypatch.setattr(nt.os, "replace", replace)
    got = nt.save_loop(paths, out, "gif")
    assert got == out[:-4] + "_2.gif" and os.path.exists(got)
    got = nt.save_loop(paths, out, "gif")
    assert got == out[:-4] + "_3.gif"
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".part")]
    assert "open in another program" in nt.save_error_text(
        PermissionError(13, "denied"))


_kept = []


def test_the_strip_is_cods_six_buttons_in_cods_order():
    # WebEngine before the QApplication (see conftest), and the widget kept
    # for Qt to reap at exit rather than collected mid-teardown.
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import frostbyte_gui                                        # noqa: F401
    from PyQt6.QtWidgets import QApplication
    _kept.append(QApplication.instance() or QApplication(["frostbyte-tests"]))
    import fb_nexrad_tools_gui as ntg
    strip = ntg.NexradToolStrip()
    _kept.append(strip)
    fired = []
    strip.on_tool = lambda name, btn: fired.append((name, btn))
    for b in strip.buttons.values():
        b.click()
    # COD's six first, in COD's order; FrostByte's own tools come after
    # them (the ⟋ cross-section), never between.
    names = [n for n, _b in fired]
    assert names[:6] == ["map", "warnings", "info", "status", "share",
                         "save"]
    # ... then FrostByte's ⌖ probe and 🔑 key (2026-09-30), ⟋ still last.
    assert names[6:] == ["probe", "key", "xsect"]
    assert all(b is strip.buttons[n] for n, b in fired)


# --- where a saved loop goes, and finding it --------------------------------
def _gui():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import frostbyte_gui
    return frostbyte_gui


def test_a_saved_loop_files_under_the_radar_nexrad_product(monkeypatch,
                                                         tmp_path):
    """The pane's save went to output/nexrad/<day>/ while a Generate of the
    same site from the same page files under output/radar_nexrad/<day>/:
    one site's radar split across two sibling folders."""
    import types
    G = _gui()
    import fb_paths
    import fb_nexrad_tools_gui as ntg
    from PIL import Image
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path))
    frames = []
    for i in range(3):
        p = tmp_path / f"scan{i}.png"
        Image.new("RGB", (20, 20), "red").save(p)
        frames.append((f"2026-09-17T00:{10 + i:02d}:00+00:00", str(p)))

    class _Dialog:
        def __init__(self, parent, loaded, size=None):
            self.kind = "zip"
            self.scale = 1.0
            self.frames = types.SimpleNamespace(value=lambda: 2)

        def exec(self):
            return True

    ran = {}
    monkeypatch.setattr(ntg, "SaveDialog", _Dialog)
    monkeypatch.setattr(ntg, "run_off_thread",
                        lambda owner, work, done: ran.update(work=work))
    # A real pane: Save paints the view it shows (export_plan), and the
    # count it reports rides a QObject parented to it.
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(["frostbyte-tests"])
    viewer = G.NexradSiteViewer()
    viewer.begin("KVWX · N0B", depth=3, code="N0B")
    viewer.add_frames(frames)
    viewer.finish()
    host = types.SimpleNamespace(nexrad_viewer=viewer,
                                 _nexrad_fps_value=lambda: 8)
    G.WeatherLauncherApp._nexrad_save(host, "KVWX", "N0B", "KVWX · N0B")
    out = ran["work"]()
    assert os.path.dirname(os.path.dirname(out)) == \
        os.path.join(str(tmp_path), "radar_nexrad"), out
    assert os.path.basename(out) == "kvwx_n0b_2f_20260917_0012.zip"


def test_open_folder_says_where_the_loop_is_when_no_browser_opens():
    import types
    G = _gui()
    said = []
    host = types.SimpleNamespace(_reveal_in_file_browser=lambda p: False,
                                 _info=lambda title, msg: said.append(msg))
    assert G.WeatherLauncherApp._nexrad_open_saved(host, "/x/kvwx.gif") is False
    assert said and "/x/kvwx.gif" in said[0]
    host._reveal_in_file_browser = lambda p: True
    said.clear()
    assert G.WeatherLauncherApp._nexrad_open_saved(host, "/x/kvwx.gif")
    assert not said


def test_revealing_a_folder_uses_each_platform_s_own_opener(monkeypatch,
                                                            tmp_path):
    """Explorer on Windows, open on macOS, xdg-open on Linux -- and a False
    back when the opener is missing or fails, instead of a print nobody
    reads."""
    import subprocess
    import sys
    G = _gui()
    reveal = G.WeatherLauncherApp._reveal_in_file_browser
    runs = []

    def run(cmd, **kw):
        runs.append(cmd[0])
        if plan["missing"]:
            raise FileNotFoundError(cmd[0])
        return subprocess.CompletedProcess(cmd, plan["rc"])
    plan = {"missing": False, "rc": 0}
    monkeypatch.setattr(subprocess, "run", run)

    monkeypatch.setattr(sys, "platform", "linux")
    assert reveal(None, str(tmp_path)) is True and runs == ["xdg-open"]
    plan["rc"] = 4
    assert reveal(None, str(tmp_path)) is False
    plan["missing"] = True
    assert reveal(None, str(tmp_path)) is False

    plan.update(missing=False, rc=0)
    runs.clear()
    monkeypatch.setattr(sys, "platform", "darwin")
    assert reveal(None, str(tmp_path)) is True and runs == ["open"]

    started = []
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(os, "startfile", started.append, raising=False)
    assert reveal(None, str(tmp_path)) is True
    assert started == [str(tmp_path)]

    def refuse(path):
        raise OSError("no association")
    monkeypatch.setattr(os, "startfile", refuse, raising=False)
    assert reveal(None, str(tmp_path)) is False

def test_the_pane_names_the_product_not_its_menu_band():
    """The pane's caption, the splash and the Saved box read 'KVWX · Other
    Products (EET)': the label was the menu band's heading, which names a
    product only for the tilt bands."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import frostbyte_gui
    W = frostbyte_gui.WeatherLauncherApp

    class _Pane:
        NEXRAD_PRODUCT_MENU = W.NEXRAD_PRODUCT_MENU
    for _band, entries in W.NEXRAD_PRODUCT_MENU:
        for code, _btn in entries:
            assert W._nexrad_product_label(_Pane(), code) == rn.PRODUCTS[code][0], code
    assert W._nexrad_product_label(_Pane(), "EET") == "Enhanced Echo Tops"
    assert W._nexrad_product_label(_Pane(), "XYZ") == "XYZ"


def test_a_saved_pane_loop_lands_beside_the_sites_other_radar_output(
        tmp_path, monkeypatch):
    """A KLOT loop saved from the pane went to nexrad/<date>, while a KLOT
    still or loop Generated from the Radar page goes to radar_nexrad/<date>:
    one site's radar output split across two sibling folders."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import fb_paths
    import frostbyte_gui
    import fb_nexrad_tools_gui as ntg
    from PIL import Image
    from PyQt6.QtWidgets import QApplication
    _app = QApplication.instance() or QApplication(["frostbyte-tests"])
    monkeypatch.setattr(fb_paths, "OUTPUT_DIR", str(tmp_path))
    scans = []
    for i in range(3):
        p = tmp_path / f"scan_{i}.png"
        Image.new("RGB", (16, 16), (40 * i, 80, 120)).save(p)
        scans.append(str(p))
    # A real pane: Save paints the view it shows (export_plan).
    viewer = frostbyte_gui.NexradSiteViewer()
    viewer.begin("KLOT · Base Reflectivity", depth=3, code="N0B")
    viewer.add_frames([(f"2026-09-17T01:1{i}:00+00:00", s)
                       for i, s in enumerate(scans)])

    class _Dialog:
        kind = "gif"
        scale = 1.0

        def __init__(self, *_a, **_k):
            self.frames = type("F", (), {"value": lambda _s: 2})()

        def exec(self):
            return True
    saved = []
    monkeypatch.setattr(ntg, "SaveDialog", _Dialog)
    monkeypatch.setattr(ntg, "run_off_thread",
                        lambda owner, work, on_done: work())
    monkeypatch.setattr(nt, "save_loop",
                        lambda keep, out, kind, fps: saved.append(out) or out)

    class _Pane:
        nexrad_viewer = viewer

        def _nexrad_fps_value(self):
            return 8
    frostbyte_gui.WeatherLauncherApp._nexrad_save(_Pane(), "KLOT", "N0B",
                                                  "KLOT · Base Reflectivity")
    assert saved, "nothing was saved"
    assert os.path.dirname(saved[0]) == fb_paths.output_dir("radar_nexrad")
