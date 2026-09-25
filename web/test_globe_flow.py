"""THE ANIMATED WIND LAYER, in a real engine.

WHY THIS FILE EXISTS. Every other layer on the globe is drawn once per
camera by draw(). This one owns a second canvas and a requestAnimationFrame
loop, and that is a different class of thing to get wrong: it can be on and
drawing nothing, on and drawing on the wrong surface, or -- the expensive
one -- left running after the reader switched it off or after a payload swap
took the wind away. None of those are visible to fb_headless.js, which
records canvas calls under node and has no rAF to run a loop on.

So this opens the baked page in QtWebEngine (offscreen, a subprocess, no
launcher) and asks the page itself, through the doors the layer exports:
window.FB_FLOW for what the layer is doing and window.FB_FLOW_UV for the
wind it is doing it with.

THE INVARIANT THAT MATTERS is the last one here: the motes are carried by the
same u/v, on the same tile precedence, that the hover readout answers from.
A flow layer that disagrees with the barb drawn over it is worse than no flow
layer -- it is a second, quieter answer to the question the map is for.

If QtWebEngine is not importable the driver exits 77 and these skip, as the
rest of the web suite does on such a runner.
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
import json
import os
import subprocess
import sys

import numpy as np
import pytest

import fb_meso_web


_DRIVER = r'''
import json, os, sys
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView   # before QApplication
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QUrl, QTimer, QEventLoop
except Exception as e:                                     # noqa: BLE001
    print("no QtWebEngine: %s" % e)
    sys.exit(77)

page = sys.argv[1]
app = QApplication(["fb-flow"])
view = QWebEngineView()
view.resize(1543, 605)
view.show()


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def js(code):
    got, loop = {}, QEventLoop()
    view.page().runJavaScript(code, lambda v: (got.__setitem__("v", v),
                                               loop.quit()))
    QTimer.singleShot(20000, loop.quit)
    loop.exec()
    return got.get("v")


def flow():
    return json.loads(js("JSON.stringify(FB_FLOW())"))


view.load(QUrl.fromLocalFile(os.path.abspath(page)))
for _ in range(400):
    spin(50)
    if js("!!(window.FB_LAYER && window.FB_FLOW)"):
        break
else:
    print("the page never came up")
    sys.exit(3)
spin(1500)
out = {}


def rack():
    return js("(function(){var e=document.getElementById('lay');var o=[];"
              "var L=e?e.querySelectorAll('label'):[];"
              "for(var i=0;i<L.length;i++)o.push(L[i].getAttribute('data-k'));"
              "return o;})()")


def ink():
    """Pixels the layer has actually put on its own canvas, and where that
    canvas sits. Sampled, not counted: a full read of a 1543x605 buffer per
    call is seconds of nothing."""
    return js("(function(){var c=document.getElementById('flowcv');"
              "if(!c) return null;var g=c.getContext('2d');"
              "var d=g.getImageData(0,0,c.width,c.height).data;var n=0;"
              "for(var i=3;i<d.length;i+=4*11)if(d[i])n++;"
              "return [n, c.width, c.height,"
              " parseInt(getComputedStyle(c).zIndex,10)];})()")


out["rack_off"] = rack()
out["before"] = flow()
js("FB_LAYER('flow', true)")
spin(2200)
out["on"] = flow()
out["ink_on"] = ink()
out["rack_on"] = rack()
# the wind the motes are carried by, against the wind the page would SAY
AT = [[-100, 42], [30, -18], [140, 30], [-20, -50]]
out["uv"] = json.loads(js("JSON.stringify([" + ",".join(
    "FB_FLOW_UV(%g,%g)" % (a, b) for a, b in AT) + "])"))
out["readout"] = json.loads(js("JSON.stringify([" + ",".join(
    "FB_SAMPLE(%g,%g)" % (a, b) for a, b in AT) + "])"))
# a camera move has to re-stamp the layer's camera, or the streaks would be
# paths across a view that no longer exists
# a page with no wind never turns the layer on, and the rest of the
# driver still has to run to the print at the bottom
cam0 = out["on"].get("cam", "")
js("FB_AIM(-40, 60, -20, 70)")
spin(1200)
out["after_turn"] = flow()
out["turned"] = (cam0 != out["after_turn"].get("cam", ""))
js("FB_LAYER('flow', false)")
spin(400)
out["off"] = flow()
out["canvas_gone"] = not js("!!document.getElementById('flowcv')")
print("FLOW " + json.dumps(out))
'''


def _wind_tile(step=1.0, with_uv=True):
    """A planet with westerlies, trades and a wave train on the jet."""
    gx, gy = np.meshgrid(np.linspace(-180, 180, 361),
                         np.linspace(85, -85, 171))
    lat_r = np.deg2rad(gy)
    u = (20.0 * np.sin(2 * lat_r) - 9.0 * np.cos(lat_r) ** 3
         + 30.0 * np.exp(-((np.abs(gy) - 44) / 12.0) ** 2))
    v = 16.0 * np.cos(np.deg2rad(gx) * 3.0) * np.exp(
        -((np.abs(gy) - 44) / 13.0) ** 2)
    return fb_meso_web.tile(
        gx, gy, u if with_uv else None, v if with_uv else None,
        name="Global", source="GFS 0.25",
        field=np.hypot(u, v) * 1.94384,
        fmeta={"label": "Wind Speed (kt)", "unit": "kt",
               "cmap": "YlOrBr", "lo": 0, "hi": 150},
        step_deg=step)


def _run(tmp_path, tiles):
    page = fb_meso_web.emit(str(tmp_path), "flow", tiles,
                            meta={"title": "animated flow",
                                  "source": "GFS 0.25"})
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    run = subprocess.run([sys.executable, "-c", _DRIVER, page],
                         capture_output=True, text=True, timeout=300, env=env)
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("FLOW ")]
    assert run.returncode == 0 and lines, (run.returncode, run.stdout[-2000:],
                                           run.stderr[-2000:])
    return json.loads(lines[-1][len("FLOW "):])


@pytest.fixture(scope="module")
def flow(tmp_path_factory):
    """One engine launch for the whole file: it is about fifteen seconds."""
    return _run(tmp_path_factory.mktemp("flow"), [_wind_tile()])


def test_the_layer_is_off_until_a_reader_turns_it_on(flow):
    """It is the only layer here that runs a frame loop, so it is the only
    one that must never arrive switched on."""
    assert "flow" in flow["rack_off"], "the rack has no animated-wind row"
    assert flow["before"]["on"] is False
    assert flow["before"]["tiles"] == 1


def test_switching_it_on_puts_motes_on_a_canvas_of_its_own(flow):
    on = flow["on"]
    assert on["on"] is True and on["n"] > 0
    assert on["vis"] > 0, "every mote is behind the camera"
    n, w, h, z = flow["ink_on"]
    assert (w, h) == (1543, 605), "the layer is not sized to the globe"
    assert z == 1, "the layer must sit over #cv and under the chrome"
    assert n > 200, "the layer is running but has drawn nothing"


def test_the_streaks_are_cut_to_the_line_work(flow):
    """Evan, 2026-09-20: the animation is not to be drawn over the legends
    or anything like them. The layer holds a mask of the whole line-work
    pass for the camera it is on, and does not stroke at all until it has
    one."""
    assert flow["on"]["masked"] is True
    assert flow["after_turn"]["masked"] is True, \
        "the mask did not follow the camera"


def test_it_holds_its_frame_budget(flow):
    """A globe page already carrying 20 MB of borders must not drop to a
    slideshow because somebody ticked a box."""
    assert flow["on"]["ms"] < 9.0, flow["on"]["ms"]


def test_turning_the_globe_re_stamps_the_camera(flow):
    """A trail is a path across the GROUND. The moment the camera moves,
    every streak on the buffer is a path across a view that is gone, and the
    layer has to notice without being told."""
    assert flow["turned"] is True
    assert flow["after_turn"]["on"] is True


def test_switching_it_off_takes_the_canvas_and_the_loop_with_it(flow):
    """An off layer costs nothing -- that is the whole bargain."""
    assert flow["off"]["on"] is False
    assert flow["canvas_gone"] is True


def test_the_motes_are_carried_by_the_wind_the_readout_answers_with(flow):
    """The invariant. A flow layer that disagrees with the barb drawn over
    it is a second, quieter answer to the question the map is for."""
    for uv, said in zip(flow["uv"], flow["readout"]):
        assert uv is not None and said is not None
        assert uv[0] == pytest.approx(said["u"], abs=0.6), (uv, said)
        assert uv[1] == pytest.approx(said["v"], abs=0.6), (uv, said)


def test_a_page_with_no_wind_has_no_switch(tmp_path):
    """An absent row where there is nothing to animate, not a dead one --
    the rule the sector switch keeps."""
    got = _run(tmp_path, [_wind_tile(with_uv=False)])
    assert "flow" not in got["rack_off"]
    assert got["before"]["tiles"] == 0
    assert got["before"]["on"] is False
