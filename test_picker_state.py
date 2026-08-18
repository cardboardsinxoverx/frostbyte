"""Launcher -> picker page: the map has to show what the launcher is aimed at.

THE PROBLEMS THESE PIN.

1. The pickers only ever talked one way. A click crossed the bridge, the tab
   below reacted, and the map went quiet the moment its 550 ms flash decayed —
   nothing on screen said which region the rows underneath were aimed at.

2. state_picker.html carried its OWN hardcoded list of which states have the
   full specialty suite, while _on_state_action decides from _SPECIALTY_STATES.
   Two copies of one set: identical today, free to drift tomorrow, and the
   drift is invisible — a state goes bright on the map while clicking it does
   nothing. The launcher now pushes the real list, so the page's copy is only a
   fallback for opening the file outside the app.
"""
import json
import os
import re
import subprocess

import pytest

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gui_web")


def _page_js(name):
    """The page's own inline script, minus any baked JSON payload block."""
    html = open(os.path.join(WEB, name), encoding="utf-8").read()
    blocks = re.findall(
        r'<script(?![^>]*type="application/json")[^>]*>(.*?)</script>',
        html, re.S)
    return "\n".join(b for b in blocks if b.strip())


def _node(name, body, tmp_path):
    """Run the page's script under a stub DOM and report what it did.

    The pickers draw straight to a 2-D context and keep their state in module
    scope, so a headless canvas that records calls is enough to answer 'did the
    armed ring get drawn' without a browser."""
    node = __import__("shutil").which("node") or __import__("shutil").which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    harness = r"""
const ops = [];
function ctxStub() {
  const c = {};
  ['clearRect','fillRect','strokeRect','beginPath','moveTo','lineTo','arc',
   'stroke','fill','save','restore','setLineDash','closePath','fillText',
   'createLinearGradient','ellipse','rect','quadraticCurveTo','bezierCurveTo',
   'drawImage','clip','translate','scale','rotate','measureText',
   'setTransform','strokeText','arcTo','createPattern','putImageData'
  ].forEach(k => { c[k] = (...a) => {
      ops.push({op: k, args: a, stroke: c.strokeStyle, dash: c._dash});
      if (k === 'createLinearGradient') return {addColorStop(){}};
      if (k === 'measureText') return {width: 10};
      return undefined; }; });
  c.setLineDash = (d) => { c._dash = d; ops.push({op:'setLineDash', args:[d]}); };
  return c;
}
function elStub(id) {
  return {id, style:{}, dataset:{}, classList:{add(){},remove(){},toggle(){}},
          children: [], appendChild(){}, addEventListener(){},
          getContext: () => ctxStub(),
          getBoundingClientRect: () => ({width: 900, height: 320, left:0, top:0}),
          set innerHTML(v){ this._h = v; }, get innerHTML(){ return this._h || ''; },
          set textContent(v){ this._t = v; }, get textContent(){ return this._t || ''; }};
}
const els = {};
global.document = {
  getElementById: (id) => (els[id] = els[id] || elStub(id)),
  querySelector: () => null, querySelectorAll: () => [],
  createElement: (t) => elStub(t),
  addEventListener(){}, head: elStub('head'), body: elStub('body'),
  // The pickers size themselves off the viewport width.
  documentElement: {clientWidth: 900, clientHeight: 400}
};
global.window = global;
global.performance = {now: () => 1000};
global.requestAnimationFrame = () => 0;
global.devicePixelRatio = 1;
global.addEventListener = () => {};
// The pickers refit on container resize; the stub only has to exist.
global.ResizeObserver = class { observe(){} unobserve(){} disconnect(){} };
global.matchMedia = () => ({matches: false, addListener(){}, addEventListener(){}});
global.console_ops = ops;
"""
    src = harness + "\n" + _page_js(name) + "\n" + body
    f = tmp_path / "run.js"
    f.write_text(src, encoding="utf-8")
    r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[:2000]
    return json.loads(r.stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------------------
# The page side
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name,arm", [
    ("region_picker.html", "wpac"),
    ("state_picker.html", "st:GA"),
])
def test_an_armed_pick_draws_a_standing_ring(name, arm, tmp_path):
    """After the flash decays the map must still show the aim — as a DASHED
    ring, which is what distinguishes it from the solid cyan of hover."""
    got = _node(name, """
      const before = console_ops.length;
      setArmed(%s);
      const after = console_ops.slice(before);
      const dashed = after.some(o => o.op === 'setLineDash' && o.args[0] &&
                                     o.args[0].length === 2);
      console.log(JSON.stringify({dashed, drew: after.length > 0}));
    """ % json.dumps(arm), tmp_path)
    assert got["drew"], "setArmed did not repaint"
    assert got["dashed"], "the armed ring is not drawn dashed"


def test_clearing_the_aim_removes_the_ring(tmp_path):
    """Arming is not a one-way door — a null clears it."""
    got = _node("region_picker.html", """
      setArmed("wpac");
      const before = console_ops.length;
      setArmed(null);
      const after = console_ops.slice(before);
      const dashed = after.some(o => o.op === 'setLineDash' && o.args[0] &&
                                     o.args[0].length === 2);
      console.log(JSON.stringify({dashed}));
    """, tmp_path)
    assert not got["dashed"]


def test_the_launcher_owns_the_active_state_list(tmp_path):
    """setActive REPLACES the page's fallback table rather than merging into
    it — a state the launcher dropped has to go dim, not stay bright."""
    got = _node("state_picker.html", """
      setActive(["GA", "FL"]);
      console.log(JSON.stringify({
        ga: !!ACTIVE.GA, fl: !!ACTIVE.FL, tx: !!ACTIVE.TX,
        n: Object.keys(ACTIVE).length}));
    """, tmp_path)
    assert got["ga"] and got["fl"]
    assert not got["tx"], "setActive merged instead of replacing"
    assert got["n"] == 2


def test_an_empty_active_list_is_ignored(tmp_path):
    """A launcher that somehow computed nothing must not blank the whole map —
    the fallback table is better than an all-dim country."""
    got = _node("state_picker.html", """
      setActive([]);
      console.log(JSON.stringify({n: Object.keys(ACTIVE).length}));
    """, tmp_path)
    assert got["n"] > 20


# ---------------------------------------------------------------------------
# The launcher side
# ---------------------------------------------------------------------------
def test_the_page_copy_matches_what_the_launcher_will_act_on():
    """The fallback table and _SPECIALTY_STATES are allowed to be separate, but
    they must not be silently WRONG — if this ever fails, the page's copy is
    stale and only the push is saving it."""
    page = _page_js("state_picker.html")
    m = re.search(r"var ACTIVE = \{(.*?)\};", page, re.S)
    active = set(re.findall(r"([A-Z]{2}):1", m.group(1)))

    gui = open(os.path.join(os.path.dirname(WEB), "frostbyte_gui.py"),
               encoding="utf-8").read()
    m2 = re.search(r"_SPECIALTY_STATES = \{(.*?)\}", gui, re.S)
    spec = {c.upper() for c in re.findall(r'"([a-z]{2})"', m2.group(1))}
    assert active == spec, (
        f"page bright-but-dead: {sorted(active - spec)}; "
        f"launcher works-but-dimmed: {sorted(spec - active)}")


class _Stub:
    """Stands in for the launcher. _push_js only reads two attributes off self,
    so it can be exercised without building a window — which is the point: this
    guard exists for the case where the window did NOT finish building."""


def test_pushing_into_a_page_that_never_loaded_is_a_no_op():
    """_push_js is called from click handlers. A picker that failed to build
    (no WebEngine, missing file, page still loading) must not take the click
    down with it."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import frostbyte_gui
    push = frostbyte_gui.WeatherLauncherApp._push_js

    push(_Stub(), "_region_view", "_region_ready", "setArmed('wpac')")

    class _Exploding:
        def page(self):
            raise AssertionError("a page that never loaded was called into")

    s = _Stub()
    s._region_view = _Exploding()
    s._region_ready = False              # loadFinished has not fired yet
    push(s, "_region_view", "_region_ready", "setArmed('wpac')")
