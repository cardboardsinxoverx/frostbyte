"""The Sat & Radar globe's colorbar marker, in a real engine.

Evan, 2026-09-28: "have a bar that scrolls up and down the colorbar (white
highlighted in black) that shows you the value of whatever the mouse cursor
is on top of". On the globe the marker is DOM over the canvas bars
(meso_globe.html keyMarkSync): it moves with the mouse without a redraw of
the planet and no canvas export carries it. It reads a bar only where the
sheet's colour IS the number -- the radar's one-colour-per-bin table, a grey
ladder -- and stays off a thermal ramp, whose colours repeat.

fb_headless.js has no layout and no pixels, so none of this is visible to
it: the page is opened in QtWebEngine (offscreen, a subprocess, no
launcher), aimed with FB_AIM, and hovered with a real mousemove at the
disc's centre. Skips (exit 77) where QtWebEngine does not import.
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

import fb_globe_overlays as GO
import fb_sat_globe
import radar_mrms as RM

# the radar sheet: 37 dBZ (the 35-40 bin) over a block of Kansas and
# Oklahoma, past-the-top over a block of the northern High Plains, nothing
# elsewhere
EXT = [-110.0, -80.0, 25.0, 50.0]
H, W = 250, 300

_DRIVER = r'''
import json, sys
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView    # before QApplication
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QUrl, QTimer, QEventLoop
except Exception as e:                                      # noqa: BLE001
    print("no QtWebEngine: %s" % e)
    sys.exit(77)

page, bundle, asks = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
app = QApplication(["fb-keymark"])
view = QWebEngineView()
view.resize(1543, 605)
view.show()


def spin(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def js(code):
    got, loop = {}, QEventLoop()

    def done(v):
        got["v"] = v
        loop.quit()
    view.page().runJavaScript(code, done)
    QTimer.singleShot(30000, loop.quit)
    loop.exec()
    return got.get("v")


view.load(QUrl.fromLocalFile(page))
for _ in range(600):
    spin(50)
    if js("!!(window.FB_OVERLAY && window.FB_AIM && window.FB_GLOBE_CENTER)"):
        break
else:
    print("the page never came up")
    sys.exit(3)
spin(1000)
js("window.FB_OVERLAY(%s); 1" % json.dumps(bundle))
for _ in range(100):
    spin(100)
    st = json.loads(js("JSON.stringify(window.FB_OVERLAY_STATE())"))
    if all(st.get(k) not in ("off", "dead") for k in bundle if k != "built"):
        break
for k in bundle:
    if k != "built":
        js("window.FB_LAYER(%s, true); 1" % json.dumps(k))
spin(800)

MOVE = """(function (leave) {
  var cv = document.getElementById('cv'), c = window.FB_GLOBE_CENTER();
  var r = cv.getBoundingClientRect(), sx = r.width / cv.width,
      sy = r.height / cv.height;
  cv.dispatchEvent(new MouseEvent(leave ? 'mouseleave' : 'mousemove',
      {clientX: r.left + c[0] * sx, clientY: r.top + c[1] * sy,
       bubbles: true}));
  return 1;
})(%s)"""
# read a moment AFTER the move: a sheet's `val` decodes on the first hover
# and the marker stands up when it lands
READ = """(function () {
  var cv = document.getElementById('cv');
  var r = cv.getBoundingClientRect(), sx = r.width / cv.width,
      sy = r.height / cv.height;
  var out = {};
  var rules = document.querySelectorAll('.kmrule'),
      tags = document.querySelectorAll('.kmtag');
  var g = cv.getContext('2d');
  for (var i = 0; i < rules.length; i++) {
    var ru = rules[i], tg = tags[i];
    if (ru.style.display !== 'block') continue;
    var x = (parseFloat(ru.style.left) + 3) / sx,
        /* the rule runs 4 px past the bar each way: its middle is the
           bar's */
        y = (parseFloat(ru.style.top) + 2 + parseFloat(ru.style.height) / 2) / sy;
    var p = g.getImageData(Math.round(x), Math.round(y), 1, 1).data;
    out[tg.textContent] = [p[0], p[1], p[2]];
  }
  return JSON.stringify(out);
})()"""
out = []
for a in asks:
    js("window.FB_AIM(%r, %r, %r, %r); 1" % tuple(a))
    spin(700)
    js(MOVE % "false")
    spin(400)
    out.append(json.loads(js(READ)))
js(MOVE % "true")
spin(100)
out.append(json.loads(js(READ)))
print("KM " + json.dumps(out))
'''


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    return fb_sat_globe.emit(str(tmp_path_factory.mktemp("keymark")))


def _radar():
    v = np.full((H, W), np.nan, np.float32)
    v[80:170, 100:200] = 37.0        # -100..-90 E, 33..42 N
    v[20:60, 20:60] = 80.0           # -108..-104 E, 44..48 N
    rgba = RM.colorize_field(v, RM.DEFAULT_PRODUCT)
    return {"label": "Base reflectivity", "valid": "12:12 UTC",
            "source": "MRMS", "key": GO._radar_colorbar(),
            "sheets": [GO._sheet(rgba, EXT, valid="12:12 UTC",
                                 source="MRMS", quantize=True)]}


def _grey_sat(pid, label, grey=128):
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., :3] = grey
    rgba[..., 3] = 255
    return {"label": label, "valid": "12:10 UTC", "source": "CIRA SLIDER",
            "mode": "imagery", "opaque": True, "birds": ["goes-19"],
            "key": GO._flat_colorbar_key(pid, label),
            "sheets": [GO._sheet(rgba, EXT, valid="12:10 UTC",
                                 source="world", photo=True)]}


def _hover(page, bundle, asks):
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    run = subprocess.run([sys.executable, "-c", _DRIVER, page,
                          json.dumps(bundle), json.dumps(asks)],
                         capture_output=True, text=True, timeout=240, env=env)
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("KM ")]
    assert run.returncode == 0 and lines, (run.returncode, run.stdout[-2000:],
                                           run.stderr[-2000:])
    return json.loads(lines[-1][3:])


def test_the_radar_bar_reads_the_bin_under_the_cursor(page):
    want = [int(RM._DBZ_COLORS[6][i:i + 2], 16) for i in (1, 3, 5)]
    echo, over, clear, left = _hover(page, {"built": "", "radar": _radar()}, [
        [-96.0, -94.0, 36.5, 38.5],           # the 37 dBZ block
        [-107.0, -105.0, 45.0, 47.0],         # past the top of the table
        [-86.0, -84.0, 44.0, 46.0],           # no echo there
    ])
    assert list(echo) == ["35–40"], echo
    assert echo["35–40"] == want, \
        "the rule stands on the bar's own 35-40 rung"
    assert list(over) == ["≥75"], over
    assert over["≥75"] == [0, 0, 0], "in the black point past 75"
    assert clear == {}, "nothing drawn there, nothing on the bar"
    assert left == {}, "the cursor left the map"


def test_a_grey_ladder_reads_its_grey_and_a_thermal_ramp_stays_bare(page):
    grey, _left = _hover(page, {"built": "", "sat": _grey_sat(
        "band_02", "Red Visible (0.64 µm)")}, [[-96.0, -94.0, 36.5, 38.5]])
    assert list(grey) == ["0.50"], grey
    # the IR ramp repeats its colours: a colour there is not a temperature
    ir, _left = _hover(page, {"built": "", "sat": _grey_sat(
        "band_13", "Clean IR Window (10.3 µm)")},
        [[-96.0, -94.0, 36.5, 38.5]])
    assert ir == {}, ir


def _valued_sat():
    """A Sandwich-keyed sheet carrying its numbers (`val`): -55.15 C (count
    200) over the central US block, colder than the scale's -110 (count 255)
    over the northern block, and NO number in a western strip -- a
    picture-only bird's share."""
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., :3] = 150
    rgba[..., 3] = 255
    bt = np.full((H, W), 218.0 - 273.15, np.float32)       # count 200
    bt[20:60, 20:60] = 163.0 - 273.15                       # count 255
    bt[:, 240:] = np.nan                                    # -86..-80 E
    GO._sheet_values_note(rgba, bt)
    sheet = GO._sheet(rgba, EXT, valid="12:10 UTC", source="world",
                      photo=True)
    assert sheet.get("val"), "the sheet did not carry its numbers"
    key = dict(GO._sandwich_colorbar(), decode="gvar")
    return {"label": "Sandwich", "valid": "12:10 UTC",
            "source": "CIRA SLIDER", "mode": "imagery", "opaque": True,
            "birds": ["goes-19"], "key": key, "sheets": [sheet]}


def test_the_sandwich_bar_reads_the_temperature_the_sheet_carries(page):
    cold, deep, bare, _left = _hover(page, {"built": "", "sat": _valued_sat()},
                                     [[-96.0, -94.0, 36.5, 38.5],
                                      [-107.0, -105.0, 45.0, 47.0],
                                      [-84.0, -82.0, 36.0, 38.0]])
    want = f"{218.0 - 273.15:.1f}°C"
    assert list(cold) == [want], cold
    # the rule stands where the bar paints -55 C: the key strip's own
    # colour for that temperature (row 0 is -110, the last row -20)
    strip = GO._sandwich_colorbar()
    import base64
    import io
    from PIL import Image
    rows = np.asarray(Image.open(io.BytesIO(base64.b64decode(strip["img"])))
                      .convert("RGB"))[:, 4]
    row = int(round((218.0 - 273.15 + 110.0) / 90.0 * (len(rows) - 1)))
    near = np.abs(rows[max(0, row - 3):row + 4].astype(int)
                  - np.asarray(cold[want])).sum(axis=1).min()
    assert near <= 30, (cold, rows[row])
    assert list(deep) == [f"{163.0 - 273.15:.1f}°C"], deep
    assert bare == {}, "no number behind that share of the picture"
