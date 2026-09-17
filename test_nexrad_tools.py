"""COD's side buttons on the NEXRAD pane: the answers (nexrad_tools) and the
strip that asks them (fb_nexrad_tools_gui). No wire: the feeds are faked."""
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
    assert [n for n, _b in fired] == ["map", "warnings", "info", "status",
                                      "share", "save"]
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
        def __init__(self, parent, loaded):
            self.kind = "zip"
            self.frames = types.SimpleNamespace(value=lambda: 2)

        def exec(self):
            return True

    ran = {}
    monkeypatch.setattr(ntg, "SaveDialog", _Dialog)
    monkeypatch.setattr(ntg, "run_off_thread",
                        lambda owner, work, done: ran.update(work=work))
    viewer = types.SimpleNamespace(
        _frames=frames, frame_paths=lambda: [p for _v, p in frames],
        set_status=lambda text: None)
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

