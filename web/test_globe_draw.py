"""The globe's pencil: ink that rides the earth, not the glass.

Evan, 2026-09-06: "i'd like to add a drawing feature on the globe browsing
pages (tropical, mesoanalysis). a really good drawing feature would be
nice." Both tabs fly the same viewer (gui_web/meso_globe.html), so the
sketch layer lives there once and lands on both.

What these tests pin, driven under node exactly the way test_globe_zoom
drives the camera:

1. GEO-ANCHORED, NOT SCREEN-STUCK. A stroke is stored in lon/lat and goes
   through the same PT/strokePts road the coastlines take — spin the
   sphere and the ink moves with the ground it was drawn about, spin the
   ground to the far side and the ink is hidden with it.

2. THE PENCIL NEVER FIGHTS THE CAMERA. An armed tool claims the left drag;
   the camera holds still under a stroke. Shift-drag still spins, so
   arming the pen never locks the view.

3. RETRACTABLE CLAIMS. The eraser removes whole strokes; undo/redo/clear
   are one ledger and every one of them reverses.

4. THE RULER IS THE ARROW'S TWIN. Two anchors on a great circle, reading
   its own range and bearing off the sphere rather than off the glass.

5. THE INK OUTLIVES THE PRODUCT. FB_LOAD swaps the payload underneath it;
   the sketch stays. (Reload persistence rides localStorage, which the
   node stub deliberately lacks — the guarded path not throwing IS the
   assertion here.)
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
import re
import shutil
import subprocess

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_meso_web                                          # noqa: E402

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _page(tmp_path):
    """A whole-world tile, so the page boots GLOBAL and opens on the
    sphere — where anchoring and the limb are real questions."""
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 3.0),
                         np.arange(-84.0, 84.1, 3.0))
    u = np.full(gx.shape, 15.0)
    v = np.zeros(gx.shape)
    t = fb_meso_web.tile(gx, gy, u, v, name="GLOBAL", source="GFS")
    return fb_meso_web.emit(str(tmp_path), "draw", [t],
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
    const cv = r.el('cv');
    const W = r.window;
    function sweep() { cv._ctx.ops.length = 0; }
    function stroke(x0, y0, x1, y1, n, mods) {
      cv.dispatch('mousedown', Object.assign({clientX: x0, clientY: y0},
                                             mods || {}));
      for (var i = 1; i <= (n || 6); i++) {
        cv.dispatch('mousemove', {clientX: x0 + (x1 - x0) * i / (n || 6),
                                  clientY: y0 + (y1 - y0) * i / (n || 6)});
        sweep();
      }
      r.fire('mouseup', {});
    }
    function paintOps(pred) {
      sweep(); W.FB_BENCH(1);
      return cv._ctx.ops.filter(pred);
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(html_path)), width, height,
           script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_a_pen_stroke_commits_in_lonlat_with_the_charts_casing(tmp_path):
    """The stroke is stored as ground, not pixels — and it paints the way
    every bright line on this page paints: a dark casing under the color,
    so ink survives a bright fill."""
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('tool', 'pen');
      stroke(600, 400, 696, 352);
      const st = W.FB_SKETCH();
      const inks = W.FB_SKETCH('list');
      const cased = paintOps(o => o.op === 'stroke' && o.lw > 3
                                  && String(o.stroke).indexOf('rgba(8,11,16') === 0);
      const inked = paintOps(o => o.op === 'stroke' && o.lw === 3
                                  && o.stroke === '#41E4FF');
      console.log(JSON.stringify({st: st, kind: inks[0].kind,
        npts: inks[0].pts.length, pt0: inks[0].pts[0],
        cased: cased.length, inked: inked.length}));
    """)
    assert got["st"]["inks"] == 1 and got["st"]["undos"] == 1
    assert got["kind"] == "pen"
    assert got["npts"] >= 3, "the drag's samples went missing"
    lon, lat = got["pt0"]
    assert -180 <= lon <= 180 and -90 <= lat <= 90, "not stored as ground"
    assert got["cased"], "no dark casing under the ink"
    assert got["inked"], "no colored stroke over the casing"


def test_the_ink_rides_the_earth_not_the_glass(tmp_path):
    """Label a point, spin the sphere west, and the label moves WITH the
    ground — then spin the point to the far side and it is hidden with
    it, exactly like a coastline."""
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('text', {lon: -80, lat: 25, text: 'ANCHOR'});
      function anchorAt() {
        var t = paintOps(o => o.op === 'fillText' && o.args[0] === 'ANCHOR');
        return t.length ? t[0].args.slice(1) : null;
      }
      const at1 = anchorAt();
      stroke(700, 400, 460, 400, 4);          // spin ~west
      const at2 = anchorAt();
      // ...and on around until the anchor is on the far side. Stepped, not
      // one fixed drag: how far a pixel of drag turns the globe depends on
      // the globe's size on the canvas, and a fixed pair of long drags that
      // once reached the far side now sails past it and back toward the limb.
      function away() {
        var v = W.FB_VIEW(), c = (v.lon0 + v.lon1) / 2;
        return Math.abs(((c - (-80)) % 360 + 540) % 360 - 180);
      }
      var guard = 0;
      while (away() < 160 && guard++ < 40) stroke(700, 400, 600, 400, 4);
      const far = anchorAt();
      console.log(JSON.stringify({at1: at1, at2: at2, far: far,
                                  away: away()}));
    """)
    assert got["at1"] and got["at2"], "the label did not paint"
    dx = got["at2"][0] - got["at1"][0]
    assert dx < -100, "the ground moved west and the ink did not: %r" % dx
    assert got["away"] >= 160, "never spun the anchor round to the far side"
    assert got["far"] is None, "ink painted through the planet"


def test_the_pencil_never_fights_the_camera(tmp_path):
    """An armed tool claims the left drag — the camera holds still under a
    stroke — while shift-drag still spins, so the pen never locks the
    view."""
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('tool', 'pen');
      const v0 = W.FB_VIEW();
      stroke(600, 400, 700, 340);
      const v1 = W.FB_VIEW();
      stroke(600, 400, 700, 400, 4, {shiftKey: true});
      const v2 = W.FB_VIEW();
      console.log(JSON.stringify({v0: v0, v1: v1, v2: v2,
                                  inks: W.FB_SKETCH().inks}));
    """)
    assert got["v0"] == got["v1"], "drawing spun the camera"
    assert got["v1"] != got["v2"], "shift-drag stopped spinning"
    assert got["inks"] == 1, "the shift-spin drew a stroke"


def test_an_arrow_is_two_anchors_with_its_head_at_the_tip(tmp_path):
    """The arrow stores tail and tip and draws the shaft as a great
    circle — dozens of short legs through the projection, not one chord
    across the glass."""
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('tool', 'arrow');
      stroke(500, 420, 780, 300);
      const inks = W.FB_SKETCH('list');
      const legs = paintOps(o => o.op === 'lineTo').length;
      console.log(JSON.stringify({kind: inks[0].kind,
        npts: inks[0].pts.length, legs: legs}));
    """)
    assert got["kind"] == "arrow"
    assert got["npts"] == 2, "an arrow is its tail and its tip"
    assert got["legs"] > 20, "the shaft is a chord, not a great circle"


def test_the_ruler_reads_range_and_bearing_off_the_sphere(tmp_path):
    """The ruler is the arrow's twin — two anchors, a great-circle leg —
    that prints its own numbers instead of a head. The distance is the
    central angle on the sphere, so it is the range a forecaster would
    quote and not a chord across the glass, and it is written the way a
    marine desk writes one: nautical miles first, bearing in three
    figures."""
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('tool', 'measure');
      stroke(500, 420, 780, 300);
      const inks = W.FB_SKETCH('list');
      const texts = paintOps(o => o.op === 'fillText').map(o => o.args[0]);
      // the math itself, asked at pairs whose answer is known
      const R = (a, b) => W.FB_SKETCH('range', {a: a, b: b});
      const g = [R([0, 0], [0, 1]).km,            // one degree of latitude
                 R([-80, 25], [-80, 25]).km,      // a point on itself
                 R([0, 0], [90, 0]).deg];         // due east on the equator
      console.log(JSON.stringify({kind: inks[0].kind, npts: inks[0].pts.length,
        readout: texts.filter(t => /nm/.test(t)), geo: g}));
    """)
    assert got["kind"] == "measure"
    assert got["npts"] == 2, "a range line is its two ends"
    assert got["readout"], "the ruler draws its own numbers on the map"
    label = got["readout"][0]
    for unit in ("nm", "mi", "km"):
        assert unit in label, f"{unit} missing from {label!r}"
    assert re.search(r"\d{3}\u00b0", label), \
        f"a bearing is written in three figures: {label!r}"

    one_deg, self_range, due_east = got["geo"]
    assert abs(one_deg - 111.195) < 0.5, "a degree of latitude is ~111.2 km"
    assert self_range == 0, "a point is no distance from itself"
    assert abs(due_east - 90.0) < 0.01, "along the equator the bearing is 090"


def test_the_eraser_retracts_whole_strokes_and_undo_returns_them(tmp_path):
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('tool', 'pen');
      stroke(600, 400, 696, 352);
      W.FB_SKETCH('tool', 'erase');
      cv.dispatch('mousedown', {clientX: 648, clientY: 376});
      r.fire('mouseup', {});
      const gone = W.FB_SKETCH().inks;
      W.FB_SKETCH('undo');
      const back = W.FB_SKETCH().inks;
      console.log(JSON.stringify({gone: gone, back: back}));
    """)
    assert got["gone"] == 0, "the eraser missed a stroke under the cursor"
    assert got["back"] == 1, "undo did not return the erased stroke"


def test_undo_redo_clear_are_one_ledger(tmp_path):
    got = _run(_page(tmp_path), """
      W.FB_SKETCH('text', {lon: -80, lat: 25, text: 'A'});
      W.FB_SKETCH('text', {lon: -70, lat: 30, text: 'B'});
      W.FB_SKETCH('clear');
      const s1 = W.FB_SKETCH();
      W.FB_SKETCH('undo');               // un-clear
      const s2 = W.FB_SKETCH();
      W.FB_SKETCH('undo');               // un-add B
      const s3 = W.FB_SKETCH();
      W.FB_SKETCH('redo');               // B back
      const s4 = W.FB_SKETCH();
      console.log(JSON.stringify({s1: s1.inks, s2: s2.inks,
                                  s3: s3.inks, s4: s4.inks}));
    """)
    assert [got["s1"], got["s2"], got["s3"], got["s4"]] == [0, 2, 1, 2]


def test_a_product_swap_keeps_the_ink(tmp_path):
    """FB_LOAD replaces the payload, not the analyst's sketch — the camera
    already survives the swap, and the ink is the same kind of state."""
    page = _page(tmp_path)
    got = _run(page, """
      W.FB_SKETCH('text', {lon: -80, lat: 25, text: 'KEEP'});
      const payload = JSON.parse(fs.readFileSync(%s, 'utf8')
        .match(/<script type="application\\/json" id="fb-data">([\\s\\S]*?)<\\/script>/)[1]);
      W.FB_LOAD(payload);
      const after = W.FB_SKETCH();
      const drawn = paintOps(o => o.op === 'fillText' && o.args[0] === 'KEEP');
      console.log(JSON.stringify({inks: after.inks, drawn: drawn.length}));
    """ % json.dumps(str(page)))
    assert got["inks"] == 1, "the swap dropped the sketch"
    assert got["drawn"] == 1, "the kept ink stopped painting"


def test_the_keyboard_arms_disarms_and_undoes(tmp_path):
    got = _run(_page(tmp_path), """
      r.fire('keydown', {key: 'd'});
      const armed = W.FB_SKETCH().tool;
      r.fire('keydown', {key: 'Escape'});
      const off = W.FB_SKETCH().tool;
      W.FB_SKETCH('text', {lon: -80, lat: 25, text: 'Z'});
      r.fire('keydown', {key: 'z', ctrlKey: true});
      const undone = W.FB_SKETCH().inks;
      console.log(JSON.stringify({armed: armed, off: off, undone: undone}));
    """)
    assert got["armed"] == "pen"
    assert got["off"] is None
    assert got["undone"] == 0


def test_each_globe_keeps_its_own_sketch_shelf(tmp_path, monkeypatch):
    """Every globe is a file:// page on one web profile, and every file://
    page shares ONE localStorage. With a shelf per page kind, a dry slot
    marked on the Satellite & Radar globe replaced the fronts drawn on the
    Mesoanalysis globe at its next reload. The satrad and space builders
    stamp their own shelf; a page with none (the meso globe, its seed)
    keeps the old one, so what is already drawn there comes back."""
    import fb_sat_globe
    import fb_space_web
    assert fb_sat_globe.build_payload()["meta"]["sketch_key"] == "satrad"
    monkeypatch.setattr(fb_space_web, "_BUILDERS",
                        {"muf": lambda: {"name": "m", "area": 1.0,
                                         "layer": "muf"}})
    space = fb_space_web.build_payload(want=("muf",))
    assert space["meta"]["sketch_key"] == "space"

    meso = _page(tmp_path / "meso")
    payload = json.loads(re.search(
        r'<script type="application/json" id="fb-data">(.*?)</script>',
        open(meso, encoding="utf-8").read(), re.S).group(1))
    payload["meta"]["sketch_key"] = "satrad"
    satrad = tmp_path / "satrad.html"
    fb_meso_web.write_viewer(payload, str(satrad))

    node = _node()
    if node is None:
        pytest.skip("node not installed")
    script = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      Object.defineProperty(this, 'src', {set: function () {}});
    };
    const shelf = {};
    const store = {getItem: k => (k in shelf ? shelf[k] : null),
                   setItem: (k, v) => { shelf[k] = String(v); }};
    function open(path) {
      return H.run(fs.readFileSync(path, 'utf8'),
                   {width: 1280, height: 800, storage: store});
    }
    function note(r, text) {
      r.window.FB_SKETCH('text', {lon: -80, lat: 25, text: text});
      r.settle();                       // the debounced save lands
    }
    function notes(r) {
      return r.window.FB_SKETCH('list').map(i => i.text);
    }
    const m1 = open(%s); note(m1, 'meso: cold front here');
    const s1 = open(%s); note(s1, 'satrad: dry slot');
    const m2 = open(%s);                // the meso page reloads
    const s2 = open(%s);
    console.log(JSON.stringify({keys: Object.keys(shelf).sort(),
                                meso: notes(m2), satrad: notes(s2)}));
    """ % (json.dumps(HEADLESS), json.dumps(str(meso)), json.dumps(str(satrad)),
           json.dumps(str(meso)), json.dumps(str(satrad)))
    res = subprocess.run([node, "-e", script], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    got = json.loads(res.stdout)
    assert got["keys"] == ["fb_sketch_field", "fb_sketch_satrad"], got
    assert got["meso"] == ["meso: cold front here"], got
    assert got["satrad"] == ["satrad: dry slot"], got


def test_typing_a_note_never_turns_the_globe_into_a_polar_disc(tmp_path):
    """N and S open the polar discs from the map. Typed into the pencil's
    note box ("Snow", "SST warm") they are letters: the window-level polar
    handler used to flip the whole globe to a disc under the note on the
    first S. The map's own N still works, and Ctrl+S is not a pole."""
    got = _run(_page(tmp_path), """
      const box = {tagName: 'INPUT', id: 'sktext'};
      const v0 = W.FB_VIEW().mode;
      'Snow SST warm'.split('').forEach(function (k) {
        r.fire('keydown', {key: k, target: box});
      });
      const typed = W.FB_VIEW().mode;
      r.fire('keydown', {key: 's', ctrlKey: true, target: {tagName: 'CANVAS'}});
      const saved = W.FB_VIEW().mode;
      r.fire('keydown', {key: 'N', target: {tagName: 'CANVAS'}});
      const pole = W.FB_VIEW().mode;
      console.log(JSON.stringify({v0: v0, typed: typed, saved: saved,
                                  pole: pole}));
    """)
    assert got["v0"] == "ortho"
    assert got["typed"] == "ortho", "typing a note re-projected the globe"
    assert got["saved"] == "ortho", "Ctrl+S opened the south polar disc"
    assert got["pole"] == "npolar", "the map's own N stopped working"
