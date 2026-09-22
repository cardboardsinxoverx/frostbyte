"""Interactive field: the readout has to land on the cell the cursor is over.

WHY THIS IS THE WHOLE TEST.

This viewer does not redraw the product — it puts the real matplotlib figure
behind a cursor and maps pixels back through the axes transform. That buys
exact agreement with the picture, and it puts the entire risk in one place: if
the pixel->data mapping is off, every number the page reports is confidently
wrong, and nothing on screen looks broken.

So the mapping is checked against matplotlib's OWN transform (ax.transData),
which is the same one that placed the ink. A pressure axis is log-scaled;
treating it as linear puts the readout a couple of thousand feet out in the
mid-levels, which is exactly where somebody is looking.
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

import pytest

import fb_field_web

LEVELS = [1000, 950, 900, 850, 800, 750, 700, 650, 600, 550, 500,
          450, 400, 350, 300, 250, 200, 150, 100]


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """A section with the real one's geometry: log pressure axis, inverted
    limits, a shear panel stealing the bottom quarter of the figure."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np

    d = tmp_path_factory.mktemp("field")
    nx = 300
    dist = np.linspace(0, 640, nx)
    lev = np.array(LEVELS, float)
    X, Y = np.meshgrid(dist, lev)
    RH = 100 * np.clip(np.exp(-((Y - 650) / 180) ** 2), 0, 1)
    T = 15 - 6.5 * (np.log(1013 / Y) * 7.2)

    fig = plt.figure(figsize=(16, 9), facecolor="#333333")
    ax1 = plt.subplot2grid((4, 4), (0, 0), rowspan=3, colspan=4)
    ax1.contourf(X, Y, RH, levels=np.linspace(0, 100, 11))
    ax1.set_yscale("log")
    ax1.set_ylim(1030, 100)
    ax1.set_xlim(0, dist[-1])
    plt.subplot2grid((4, 4), (3, 0), rowspan=1, colspan=4, sharex=ax1).plot(dist, dist)

    out = fb_field_web.emit(
        str(d), "sec", fig=fig, ax=ax1, x=dist, y=lev,
        fields=[fb_field_web.field("rh", "RH", RH, "%", 0),
                fb_field_web.field("t", "T", T, "°C", 1)],
        meta={"title": "Cross-Section", "xunit": "nm", "yunit": "hPa"})

    # Ground truth from the transform that actually drew the figure.
    dpi = fb_field_web.BACKDROP_DPI
    W = fig.get_size_inches()[0] * dpi
    H = fig.get_size_inches()[1] * dpi
    probes = []
    for xv, yv in [(0.0, 1000.0), (320.0, 500.0), (640.0, 100.0),
                   (160.0, 850.0), (480.0, 250.0), (100.0, 300.0)]:
        px, py = ax1.transData.transform((xv, yv))
        # matplotlib's display origin is bottom-left in figure pixels at the
        # figure's own dpi; convert to top-left at the backdrop dpi.
        k = dpi / fig.dpi
        probes.append({"px": px * k, "py": H - py * k, "x": xv, "y": yv})
    plt.close(fig)
    return out, probes


def _run(page, body, tmp_path):
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    html = open(page, encoding="utf-8").read()
    scripts = re.findall(
        r"<script(?![^>]*type=\"application/json\")[^>]*>(.*?)</script>", html, re.S)
    blob = re.search(r'id="fb-field" type="application/json">(.*?)</script>',
                     html, re.S).group(1)
    harness = """
const els = {};
function elStub(id){
  const e={id,style:{},dataset:{},children:[],_cls:new Set(),
    classList:{add:c=>e._cls.add(c),remove:c=>e._cls.delete(c),
      toggle:(c,f)=>{if(f===undefined)e._cls.has(c)?e._cls.delete(c):e._cls.add(c);
                     else f?e._cls.add(c):e._cls.delete(c);},
      contains:c=>e._cls.has(c)},
    appendChild(c){this.children.push(c);return c;},
    addEventListener(k,f){(this._h=this._h||{})[k]=f;},
    fire(k,ev){if(this._h&&this._h[k])this._h[k].call(this,ev||{});},
    getBoundingClientRect:()=>({left:0,top:0,width:e.clientWidth,height:e.clientHeight}),
    getContext:()=>ctx, complete:true};
  Object.defineProperty(e,'textContent',{get(){return e._t||'';},set(v){e._t=v;},configurable:true});
  Object.defineProperty(e,'innerHTML',{get(){return e._i||'';},set(v){e._i=v;},configurable:true});
  return e;
}
const ops=[];
const ctx={clearRect(){},save(){},restore(){},beginPath(){},moveTo(){},lineTo(){},
  stroke(){},fill(){},setLineDash(){},arc(...a){ops.push({op:'arc',args:a});}};
global.document={getElementById:id=>(els[id]=els[id]||elStub(id)),
  createElement:()=>elStub('new'), querySelector:()=>elStub('q'),
  querySelectorAll:()=>[], addEventListener(){}, body:elStub('body'),
  documentElement:{clientWidth:1200,clientHeight:800}};
global.window=global;
global.addEventListener=()=>{};
global.performance={now:()=>0};
global.requestAnimationFrame=()=>0;
global.devicePixelRatio=1;
global.ResizeObserver=class{observe(){}disconnect(){}};
global.__els=els; global.__ops=ops;
els['fb-field']=elStub('fb-field');
els['fb-field'].textContent=process.env.FB_FIELD_BLOB;
"""
    page_js = "\n".join(scripts)
    tail = "})(); }"
    assert page_js.rstrip().endswith(tail), "the viewer's closure shape changed"
    cut = page_js.rstrip()[: -len(tail)]
    src = harness + "\n" + cut + "\n" + body + "\n" + tail
    f = tmp_path / "run.js"
    f.write_text(src, encoding="utf-8")
    r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=60,
                       env=dict(os.environ, FB_FIELD_BLOB=blob))
    assert r.returncode == 0, r.stderr[:2000]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_a_pixel_maps_back_to_the_cell_matplotlib_drew_there(built, tmp_path):
    """The load-bearing test. Six points across the section, converted to
    pixels by ax.transData, must come back out of the page's px2x/px2y as the
    same data coordinates."""
    page, probes = built
    got = _run(page, """
      // The page scales the backdrop to the pane; pin it 1:1 for the test so
      // the assertion is about the transform, not about layout.
      __els.fig.clientWidth = D.image.w;
      __els.fig.clientHeight = D.image.h;
      const probes = JSON.parse(process.env.FB_PROBES);
      console.log(JSON.stringify(probes.map(p => ({
        x: px2x(p.px), y: px2y(p.py)
      }))));
    """.replace("process.env.FB_PROBES", json.dumps(json.dumps(probes))), tmp_path)

    for want, back in zip(probes, got):
        assert back["x"] == pytest.approx(want["x"], abs=1.0), \
            f"x at ({want['x']}, {want['y']})"
        # Pressure: 1% is well inside one model level's thickness.
        assert back["y"] == pytest.approx(want["y"], rel=0.01), \
            f"pressure at ({want['x']}, {want['y']})"


def test_the_log_pressure_axis_is_not_treated_as_linear(built, tmp_path):
    """The specific way this breaks silently: read the MIDDLE of the axes and
    a linear reading gives ~565 hPa where the log axis says ~321."""
    page, _ = built
    got = _run(page, """
      __els.fig.clientWidth = D.image.w;
      __els.fig.clientHeight = D.image.h;
      const r = D.axes.px;
      const midY = (r[1] + r[3]) / 2;
      const lin = D.axes.ylim[0] + 0.5 * (D.axes.ylim[1] - D.axes.ylim[0]);
      console.log(JSON.stringify({got: px2y(midY), linear: lin}));
    """, tmp_path)
    assert got["linear"] == pytest.approx(565, abs=2)
    assert got["got"] == pytest.approx(321, abs=6), \
        "the mid-axis pressure reads linear — the log scale was ignored"


def test_a_cursor_outside_the_axes_reports_nothing(built, tmp_path):
    """The figure has a shear panel and a title block; a cursor over those is
    not over the section and must not be given a section reading."""
    page, _ = built
    got = _run(page, """
      __els.fig.clientWidth = D.image.w;
      __els.fig.clientHeight = D.image.h;
      const r = D.axes.px;
      console.log(JSON.stringify({
        inside:  inAxes((r[0]+r[2])/2, (r[1]+r[3])/2),
        below:   inAxes((r[0]+r[2])/2, r[3] + 60),   // the shear panel
        above:   inAxes((r[0]+r[2])/2, r[1] - 40),   // the title
        left:    inAxes(r[0] - 30, (r[1]+r[3])/2)    // the y-axis labels
      }));
    """, tmp_path)
    assert got["inside"] and not got["below"] and not got["above"] and not got["left"]


def test_columns_are_thinned_by_dropping_not_averaging(built, tmp_path):
    """A hover must report a value the model produced at a place it produced
    it. A smoothed column is neither, so thinning takes every nth column."""
    page, _ = built
    html = open(page, encoding="utf-8").read()
    D = json.loads(re.search(r'id="fb-field" type="application/json">(.*?)</script>',
                             html, re.S).group(1))
    step = D["grid"]["thinned"]
    assert step >= 1
    assert len(D["grid"]["x"]) <= fb_field_web.MAX_COLS
    # x[0] is the route start and the spacing is the original grid's, times step.
    assert D["grid"]["x"][0] == 0
    dx = D["grid"]["x"][1] - D["grid"]["x"][0]
    # Coordinates go on the wire rounded, so the tolerance is the rounding.
    assert dx == pytest.approx((640 / 299) * step, abs=1e-3)


def test_every_field_keeps_its_rows_aligned_to_the_levels(built, tmp_path):
    page, _ = built
    html = open(page, encoding="utf-8").read()
    D = json.loads(re.search(r'id="fb-field" type="application/json">(.*?)</script>',
                             html, re.S).group(1))
    ny, nx = len(D["grid"]["y"]), len(D["grid"]["x"])
    for f in D["fields"]:
        assert len(f["values"]) == ny, f["key"]
        assert all(len(r) == nx for r in f["values"]), f["key"]
