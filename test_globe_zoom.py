"""The field globe under the wheel: it stays a globe, driven for real.

test_meso_web pins the SOURCE of the stay-a-globe rule (the SG gate, the
anchor formula, FB_VIEW's honest cap); this file drives the shipped page
under node and watches the camera itself. The rules a wheel burst must
keep, from Evan's ask ("just stay as the globe when you zoom in and
out"):

1. DEEP ZOOM NEVER CHANGES MODE. Twenty-five notches in — a span far past
   the old 65° glide point — and FB_VIEW still answers "ortho". The same
   at 75°N, where the old handoff would have landed on the npolar disc.

2. THE GROUND UNDER THE CURSOR STAYS UNDER THE CURSOR. The anchor is what
   made the old glide bearable, so the globe that no longer glides has to
   keep it: right-click the same pixel before and after the burst and the
   page must name (near enough) the same coordinates.

3. OUT STILL FLOORS AT THE PLANET, ON THE SPHERE. The fit is the smallest
   the sphere gets; no notch out of it ever lands on flat.

4. THE VIEW BOX FOLLOWS THE ZOOM. A zoomed sphere answers FB_VIEW with
   the cap it actually shows, not the fixed hemisphere — that answer is
   what earns it fine overlay sheets.
"""
import json
import os
import shutil
import subprocess

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_meso_web                                          # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _page(tmp_path):
    """A whole-world tile (span 360 ≥ 300), so the page boots GLOBAL and
    opens on the sphere — the field globe, SG never set."""
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 3.0),
                         np.arange(-84.0, 84.1, 3.0))
    u = np.full(gx.shape, 15.0)
    v = np.zeros(gx.shape)
    t = fb_meso_web.tile(gx, gy, u, v, name="GLOBAL", source="GFS")
    return fb_meso_web.emit(str(tmp_path), "zoom", [t],
                            meta={"title": "Wind", "source": "GFS",
                                  "valid": "06 Sep 2026 12Z"})


def _run(html_path, script, width=1280, height=800):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      this.onload = null; this.onerror = null;
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(html_path)), width, height,
           script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# One wheel burst, ops recorder swept between notches (each notch repaints,
# and the recorder otherwise keeps every op of every frame).
_BURST = """
    function burst(n, x, y, dy) {
      for (var i = 0; i < n; i++) {
        cv.dispatch('wheel', {deltaY: dy, clientX: x, clientY: y,
                              preventDefault: function () {}});
        r.el('cv')._ctx.ops.length = 0;
      }
    }
    function ground(x, y) {
      cv.dispatch('contextmenu', {clientX: x, clientY: y,
                                  preventDefault: function () {}});
      var d = r.window.FB_TAKE_DETAIL();
      return d ? [d.lon, d.lat] : null;
    }
"""


def test_deep_zoom_stays_orthographic_and_anchored(tmp_path):
    got = _run(_page(tmp_path), _BURST + """
      const cv = r.el('cv');
      const opened = r.window.FB_VIEW();
      const before = ground(900, 300);
      burst(25, 900, 300, -120);
      const after = ground(900, 300);
      console.log(JSON.stringify({opened: opened, before: before,
                                  after: after, view: r.window.FB_VIEW()}));
    """)
    assert got["opened"]["mode"] == "ortho", "the planet no longer orbits"
    v = got["view"]
    assert v["mode"] == "ortho", (
        "25 notches in and the globe stopped being a globe: %r" % (v,))
    # Far past the old 65-degree glide point, and the box says so.
    assert v["span"] < 30, v
    # The ground under the cursor held still through the whole burst.
    assert got["before"] and got["after"], "the cursor left the sphere"
    assert abs(got["after"][0] - got["before"][0]) < 1.0, got
    assert abs(got["after"][1] - got["before"][1]) < 1.0, got


def test_a_polar_zoom_is_not_handed_the_disc(tmp_path):
    got = _run(_page(tmp_path), _BURST + """
      const cv = r.el('cv');
      // stand over ~75N first: drag the pole down into view, then zoom
      cv.dispatch('mousedown', {clientX: 640, clientY: 400});
      cv.dispatch('mousemove', {clientX: 640, clientY: 640});
      r.fire('mouseup', {});
      const before = ground(640, 300);
      burst(18, 640, 300, -120);
      console.log(JSON.stringify({before: before,
                                  view: r.window.FB_VIEW()}));
    """)
    assert got["before"] and got["before"][1] > 55, (
        "the drag never brought the high latitudes under the cursor: %r"
        % (got,))
    assert got["view"]["mode"] == "ortho", (
        "a polar zoom still glides onto the disc: %r" % (got["view"],))


def test_zooming_back_out_floors_on_the_whole_planet(tmp_path):
    got = _run(_page(tmp_path), _BURST + """
      const cv = r.el('cv');
      burst(25, 900, 300, -120);
      burst(60, 900, 300, 120);
      console.log(JSON.stringify({view: r.window.FB_VIEW()}));
    """)
    v = got["view"]
    assert v["mode"] == "ortho", "the way out left the sphere: %r" % (v,)
    # The fit shows the whole visible cap: FB_VIEW's 70-degree ceiling.
    assert v["span"] == 140, v


def test_the_view_box_tightens_with_the_zoom(tmp_path):
    got = _run(_page(tmp_path), _BURST + """
      const cv = r.el('cv');
      const spans = [r.window.FB_VIEW().span];
      for (var k = 0; k < 5; k++) {
        burst(5, 640, 400, -120);
        spans.push(r.window.FB_VIEW().span);
      }
      console.log(JSON.stringify({spans: spans}));
    """)
    spans = got["spans"]
    assert spans[0] == 140
    assert all(b <= a for a, b in zip(spans, spans[1:])), spans
    assert spans[-1] < 20, ("the overlay fetcher would still be handed a "
                            "hemisphere: %r" % (spans,))


def test_a_swapped_payload_brings_its_own_ground(tmp_path):
    """The shipped seed globes are baked with a 2048x1024 relief and the
    live rebuild swapped in over them (FB_LOAD) carries the full-resolution
    picture. The page decoded ONE relief per page, so the seed's ~20 km/px
    terrain stayed under the live weather for the whole first session. A
    payload with different ground is decoded and drawn; the same ground
    swapped in again is not decoded twice."""
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 3.0),
                         np.arange(-84.0, 84.1, 3.0))
    t = fb_meso_web.tile(gx, gy, np.full(gx.shape, 15.0), np.zeros(gx.shape),
                         name="GLOBAL", source="GFS")
    page = fb_meso_web.emit(str(tmp_path), "relief", [t],
                            meta={"title": "Wind", "source": "GFS",
                                  "valid": "06 Sep 2026 12Z",
                                  "bare_relief": True,
                                  "relief": "data:image/png;base64,SEED"})
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    const decodes = [];
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 64; this.height = 32;
      Object.defineProperty(this, 'src', {set: function (v) {
        self.tag = v; decodes.push(v);
        if (self.onload) self.onload();
      }});
    };
    const html = fs.readFileSync(%s, 'utf8');
    const r = H.run(html, {width: 1280, height: 800});
    const payload = JSON.parse(html.match(
      /<script type="application\\/json" id="fb-data">([\\s\\S]*?)<\\/script>/)[1]);
    // every canvas the page makes from here on, so the world sheet's blit
    // of the ground can be read back by which picture it drew
    const made = [];
    const mk = r.doc.createElement.bind(r.doc);
    r.doc.createElement = function (tag) {
      var el = mk(tag); made.push(el); return el;
    };
    function groundDrawn() {
      r.window.FB_BENCH(1);
      var tags = {};
      made.forEach(function (el) {
        ((el._ctx || {}).ops || []).forEach(function (o) {
          if (o.op === 'drawImage' && o.args[0] && o.args[0].tag)
            tags[o.args[0].tag] = 1;
        });
      });
      return Object.keys(tags).sort();
    }
    const before = decodes.slice();
    const live = JSON.parse(JSON.stringify(payload));
    live.meta.relief = 'data:image/png;base64,LIVE';
    r.reset();
    r.window.FB_LOAD(live);
    r.settle();
    const afterLive = decodes.slice();
    const drawn = groundDrawn();
    r.window.FB_LOAD(JSON.parse(JSON.stringify(live)));
    r.settle();
    console.log(JSON.stringify({before: before, afterLive: afterLive,
                                afterSame: decodes.slice(), drawn: drawn}));
    """ % (json.dumps(HEADLESS), json.dumps(str(page)))
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout)
    seed, live = "data:image/png;base64,SEED", "data:image/png;base64,LIVE"
    assert got["before"] == [seed], got
    assert got["afterLive"] == [seed, live], \
        "the live payload's ground was never decoded: %r" % got
    assert got["drawn"] == [live], \
        "the globe is still drawing the seed's ground: %r" % got
    assert got["afterSame"] == got["afterLive"], \
        "the same ground was decoded twice: %r" % got
