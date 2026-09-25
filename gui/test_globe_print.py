"""The branded print: point-and-click products in the Minimal plate.

Evan, 2026-09-06: the WYSIWYG products off the globe should wear the same
brand as a Minimal launcher chart — title block, run line, framed map,
the chart-ladder colorbar — while the MAP stays exactly the globe view
that was on screen. The seam that makes that safe is division of
testimony: the PAGE hands over one chrome-free frame plus what its legend
claims (colorbarSpec — the same resolver the screen draws from), and the
LAUNCHER composes the furniture with fb_banner's actual Minimal header.
Neither side re-implements the other, so neither can drift from it.

What must hold:

1. THE PAGE'S BAR AND THE PRINTED BAR ARE ONE RESOLVER. drawColorbar
   draws colorbarSpec(); FB_PRINT ships colorbarSpec(). A second ladder
   is a legend that can lie about the picture.

2. THE PRINT FRAME CARRIES NO LEGEND PIXELS. PRINTING suppresses the
   on-canvas bar for exactly one frame — the plate rebuilds it as
   furniture, and a bar baked into the map would say everything twice.

3. EVERY FAILURE FALLS BACK TO PIXELS. No FB_PRINT on an old page, no
   composer on a stub owner, a compose that throws — each lands on the
   raw fbExportPNG road, which brands nothing but always captures.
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
import base64
import io
import json
import os
import re
import shutil
import subprocess

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import fb_mapwin                                            # noqa: E402
import fb_meso_web                                          # noqa: E402
import frostbyte_gui as G                                   # noqa: E402
from PyQt6.QtWidgets import QApplication                    # noqa: E402

app = QApplication.instance() or QApplication(["frostbyte-tests"])

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


@pytest.fixture(scope="module")
def win():
    w = G.WeatherLauncherApp()
    yield w
    w.close()


def _template():
    with open(os.path.join(HERE, "gui_web", "meso_globe.html"),
              encoding="utf-8") as fh:
        return fh.read()


# ---------------------------------------------------------------------------
# the page's half, on the source
# ---------------------------------------------------------------------------
def test_the_screen_bar_and_the_print_ship_one_resolver():
    js = _template()
    assert "function colorbarSpec()" in js
    body = js.split("function drawColorbar()", 1)[1]
    assert "colorbarSpec()" in body[:400], (
        "the on-screen bar no longer draws the shared spec")
    prnt = js.split("window.FB_PRINT", 1)[1]
    assert "colorbarSpec()" in prnt[:1600], (
        "the print no longer ships the shared spec")


def test_the_print_frame_suppresses_the_canvas_legend():
    js = _template()
    body = js.split("function drawColorbar()", 1)[1]
    assert re.search(r"^\s*if \(PRINTING\) return;", body, re.M), (
        "the print frame would bake a second colorbar into the map")
    prnt = js.split("window.FB_PRINT", 1)[1][:1600]
    assert "PRINTING = true;" in prnt and "PRINTING = false;" in prnt


def test_the_print_frame_moves_the_coordinates_to_the_chart_frame():
    """A launcher chart carries its lat/lon OUTSIDE the map box. The print
    does the same: the in-map number chips are dropped for the frame
    (anchor emptied under PRINTING) and edgeTicks hands the plate the
    crossings to label instead — stepping on the SAME ladder as the
    dashed lines they name (gratStep on both sides)."""
    js = _template()
    assert "if (PRINTING) anchor.length = 0;" in js, (
        "a print would carry its coordinates twice")
    assert "function edgeTicks()" in js
    assert "function gratStep(" in js
    assert "gratStep(vspan)" in js, "the grid no longer steps on gratStep"
    assert "gratStep(spanNow())" in js.split("function edgeTicks()", 1)[1][:600]


def test_the_plate_wears_the_charts_own_slate():
    """The plate's surround is weather_maps.FIG_BG_COLOR, copied (importing
    the engine for one literal is a boot cost the GUI must not pay) and
    pinned here against the source, tripwire-style."""
    # Resolved into a name first, then opened -- deliberately not both in one
    # breath. Opening the resolver's result inline is the shape
    # test_check_scripts.py looks for to find the thermo extract scripts, and
    # this file is not one of them: it greps the globe's JavaScript too, so
    # "every ^ literal in here searches the engine" is not true of it.
    wm_src = _fb_sources.source("weather_maps")
    with open(wm_src, encoding="utf-8") as fh:
        m = re.search(r"^FIG_BG_COLOR = '([^']+)'", fh.read(), re.M)
    assert m, "weather_maps no longer names FIG_BG_COLOR"
    with open(os.path.join(HERE, "frostbyte_gui.py"),
              encoding="utf-8") as fh:
        body = fh.read().split("def _keep_globe_print", 1)[1]
        body = body.split("def _keep_mesoanalysis_preview", 1)[0]
    assert f'set_facecolor("{m.group(1)}")' in body, (
        "the print plate's slate drifted from the charts'")


# ---------------------------------------------------------------------------
# the page's half, driven
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _page(tmp_path, axes=True):
    gx, gy = np.meshgrid(np.arange(-180.0, 180.1, 3.0),
                         np.arange(-84.0, 84.1, 3.0))
    u = np.full(gx.shape, 25.0)
    v = np.zeros(gx.shape)
    # the jet key rides only on a page that traced axes (setKeys' gate)
    ax = ([{"pts": [[-110.0, 40.0], [-100.0, 42.0]], "cls": "PFJ"}]
          if axes else None)
    t = fb_meso_web.tile(gx, gy, u, v, name="GLOBAL", source="GFS", axes=ax)
    return fb_meso_web.emit(str(tmp_path), "print", [t],
                            meta={"title": "300 mb Wind", "source": "GFS",
                                  "valid": "06 Sep 2026 12Z"})


def test_the_page_testifies_to_what_it_was_showing(tmp_path):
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
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: 1280, height: 800});
    const cv = r.el('cv');
    // Zoomed in, so the frame edges are ground and earn their labels; at
    // the whole-planet fit the frame is sky and honestly gets none.
    for (var i = 0; i < 15; i++) {
      cv.dispatch('wheel', {deltaY: -120, clientX: 700, clientY: 380,
                            preventDefault: function () {}});
      r.el('cv')._ctx.ops.length = 0;
    }
    const out = r.window.FB_PRINT();
    console.log(JSON.stringify({raw: out}));
    """ % (json.dumps(HEADLESS), json.dumps(str(_page(tmp_path))))
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    raw = json.loads(res.stdout)["raw"]
    assert raw, "FB_PRINT answered nothing on a live page"
    b = json.loads(raw)
    assert b["png"].startswith("data:image/png")
    assert "300 mb Wind" in b["title"]
    assert b["spec"]["label"] == "Wind Speed (kt)", (
        "a wind tile no longer resolves the theme ramp spec")
    assert len(b["spec"]["ticks"]) >= 2 and b["spec"]["ramp"]
    assert b["kind"] == "line" and len(b["keys"]) == 4
    assert b["view"]["mode"] == "ortho"
    assert b["edges"]["left"] and b["edges"]["bottom"], (
        "a zoomed frame crossed by the graticule earned no edge labels")
    pat = re.compile(r"^(EQ|0|180|\d+[NSEW])$")
    for _pos, lab in b["edges"]["left"] + b["edges"]["bottom"]:
        assert pat.match(lab), lab


def test_the_whole_planet_fit_earns_no_edge_labels(tmp_path):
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
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: 1280, height: 800});
    const b = JSON.parse(r.window.FB_PRINT());
    console.log(JSON.stringify({edges: b.edges}));
    """ % (json.dumps(HEADLESS), json.dumps(str(_page(tmp_path))))
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    edges = json.loads(res.stdout)["edges"]
    assert edges["left"] == [] and edges["bottom"] == [], (
        "sky at the frame must not be labeled as coordinates")


def test_no_axes_no_jet_key(tmp_path):
    """A page that traced no jet axes -- the Satellite & Radar globe -- hands
    the composer no jet key, on either export road (Evan, 2026-09-25: its
    capture came back with an AJ/PFJ/STJ strip under a satellite picture)."""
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
    const r = H.run(fs.readFileSync(%s, 'utf8'), {width: 1280, height: 800});
    const b = JSON.parse(r.window.FB_PRINT());
    console.log(JSON.stringify({keys: b.keys}));
    """ % (json.dumps(HEADLESS),
           json.dumps(str(_page(tmp_path, axes=False))))
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["keys"] == [], (
        "a page with no jet axes still exports a jet key")
    js = _template()
    exp = js.split("function fbExportPNG", 1)[1].split("window.FB_PRINT", 1)[0]
    assert "hasJetAxes()" in exp, "the raw capture lost its jet-axes gate"


# ---------------------------------------------------------------------------
# the launcher's half: the composer
# ---------------------------------------------------------------------------
def _map_png(w=120, h=80):
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    fig = Figure(figsize=(w / 100, h / 100), dpi=100)
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1])
    ax.set_facecolor("#123a5e")
    ax.set_xticks([]); ax.set_yticks([])
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=100)
    return ("data:image/png;base64,"
            + base64.b64encode(buf.getvalue()).decode("ascii"))


def _bundle(**over):
    b = {"png": _map_png(),
         "title": "Global 1000-500 mb Thickness",
         "sub": "GFS 0.25° · 06 Sep 2026 04Z",
         "spec": {"label": "1000-500 mb Thickness (dam)",
                  "lo": 474.0, "hi": 600.0,
                  "ticks": [474, 492, 510, 528, 546, 564, 582, 600],
                  "ramp": [[30, 40, 150], [80, 120, 220], [190, 210, 235],
                           [235, 220, 180], [220, 150, 80], [170, 40, 30]]},
         "keys": [["AJ", "#6ec6ff"], ["PFJ", "#ffd54f"],
                  ["STJ", "#ef9a9a"], ["superposed", "#f48fb1"]],
         "kind": "line",
         "theme": {"bg": "#08131f", "surface": "#0e1a29",
                   "accent": "#00BFFF", "accent_bright": "#aee6ff",
                   "text": "#e6e9f0", "muted": "#7f97ad",
                   "border": "#24435f"},
         "view": {"mode": "ortho", "span": 24.0}}
    b.update(over)
    return b


@pytest.fixture
def sandboxed(win, tmp_path, monkeypatch):
    routed = []
    monkeypatch.setattr(
        win, "_capture_scratch_path",
        lambda label, ext=".png", product="mesoanalysis":
        str(tmp_path / "print.png"))
    monkeypatch.setattr(win, "_route_preview_batch",
                        lambda paths, cap: routed.append((paths, cap)))
    return win, routed


def test_the_plate_grows_around_the_map_untouched(sandboxed):
    win, routed = sandboxed
    path = win._keep_globe_print(_bundle(), "Thickness — globe view",
                                 "Global")
    assert path and os.path.isfile(path)
    from matplotlib import image as mimage
    out = mimage.imread(path)
    # Header above, key strip and colorbar below: strictly taller, never
    # narrower, and the 120x80 map itself was never resampled to fit.
    assert out.shape[0] > 80 + 60
    assert out.shape[1] >= 120
    assert routed and routed[0][1] == "Thickness — globe view — Global"


def test_the_header_is_fb_banners_own(sandboxed, monkeypatch):
    import fb_banner
    from matplotlib.figure import Figure
    win, _ = sandboxed
    calls = []
    real = fb_banner.draw_lite_banner
    monkeypatch.setattr(fb_banner, "draw_lite_banner",
                        lambda *a, **k: calls.append((a, k)) or real(*a, **k))
    texts = []
    real_text = Figure.text
    monkeypatch.setattr(Figure, "text",
                        lambda self, *a, **k: texts.append(
                            k.get("s") if "s" in k else
                            (a[2] if len(a) > 2 else "")) or
                        real_text(self, *a, **k))
    win._keep_globe_print(_bundle(valid="06 Sep 2026 0400Z"), "x", "Global")
    assert calls, "the brand header is no longer the Minimal banner"
    args, kwargs = calls[0]
    assert args[1] == "Global 1000-500 mb Thickness"
    assert args[2] == "GFS 0.25° · 06 Sep 2026 04Z"
    # draw_lite_banner draws no brand of its own here -- its fixed LITE_BAND
    # margins assume a whole-figure product tall enough to hold more than
    # one extra line, which this composer's map-sized figure is not (a
    # second brand line pushed the title/sub row up past the top of the
    # canvas and clipped it). The valid time and the house credit are drawn
    # separately instead, off this composer's own head/fig_h budget (Evan,
    # 2026-09-22: its own row, then "Chart by Evan J. Lane · FROSTBYTE" on
    # a third row below that; "fix the exported pngs too") -- see
    # _keep_globe_print.
    assert kwargs.get("brand") is None
    # fb_valid_time.enrich grew the weekday (and this machine's local
    # clock) out of the page's bare Z time, the way every chart header
    # does. The UTC halves are stable whatever zone the suite runs in.
    joined = "\n".join(texts)
    assert "Sun 06 Sep 2026" in joined and "0400Z" in joined
    assert fb_banner.LITE_BRAND in texts
    assert any("doi:10.5281/zenodo" in t for t in texts)


@pytest.mark.parametrize("w,h", [(1914, 1015), (900, 420)])
def test_the_credit_rows_sit_in_the_header_not_the_map(sandboxed,
                                                       monkeypatch, w, h):
    """Evan, 2026-09-22, of a 1:1 worldwide storm print: the valid time
    and "Chart by Evan J. Lane · FROSTBYTE" belong under the cyan source
    line, top right. They were hung off draw_lite_banner's hairline, which
    sits a FRACTION of the figure down -- ~0.7 in on a pane-sized print --
    so on a tall one they landed inside the map, faint over the land. Both
    a pane-sized and a short print: every row above the map's top edge, at
    the source line's own size, sharing its right edge."""
    import fb_banner
    from matplotlib.figure import Figure
    win, _ = sandboxed
    seen = []
    real_save = Figure.savefig
    monkeypatch.setattr(Figure, "savefig",
                        lambda self, *a, **k: seen.append(self)
                        or real_save(self, *a, **k))
    sub = ("NHC advisories · NRL/JTWC worldwide feed · ATCF best track + "
           "guidance · NHC & JTWC outlooks")
    assert win._keep_globe_print(
        _bundle(png=_map_png(w, h), title="Tropical Systems — Worldwide",
                sub=sub, valid="22 Sep 2026 1604Z", spec=None,
                kind="swatch", keys=[["TD", "#00bfff"], ["TS", "#00fa9a"]]),
        "Tropical Systems", "Worldwide")
    fig = seen[-1]
    r = fig.canvas.get_renderer()
    map_ax = max(fig.axes, key=lambda a: a.get_position().height)
    map_top = map_ax.get_window_extent(r).y1
    by_text = {t.get_text(): t for t in fig.texts}
    t_sub, t_cred = by_text[sub], by_text[fb_banner.LITE_BRAND]
    t_valid = next(t for t in fig.texts if "1604Z" in t.get_text())
    rows = [t_sub, t_valid, t_cred]
    ext = [t.get_window_extent(r) for t in rows]
    # Stacked in that order, top down, and all of them clear of the map.
    assert ext[0].y0 > ext[1].y1 - 1 and ext[1].y0 > ext[2].y1 - 1
    assert min(e.y0 for e in ext) > map_top, "a credit row is on the map"
    assert max(e.y1 for e in ext) <= fig.bbox.height
    # The Minimal rule: same size as the blue row, flush with its end.
    assert t_cred.get_fontsize() == t_valid.get_fontsize() \
        == t_sub.get_fontsize()
    assert abs(ext[2].x1 - ext[0].x1) < 1.5 and abs(ext[1].x1 - ext[0].x1) < 1.5


def test_edge_labels_widen_the_frame_margin(sandboxed):
    """A print with coordinate labels gets the chart's label margin; one
    without them (whole-planet fit) stays tight. The map pixels are the
    same either way — only the plate grows."""
    win, _ = sandboxed
    p1 = win._keep_globe_print(_bundle(), "x", "Global")
    from matplotlib import image as mimage
    tight = mimage.imread(p1).shape[1]
    p2 = win._keep_globe_print(
        _bundle(edges={"left": [[20.0, "45N"], [60.0, "40N"]],
                       "bottom": [[30.0, "110W"], [90.0, "100W"]]}),
        "x", "Global")
    labeled = mimage.imread(p2).shape[1]
    assert labeled > tight, "edge labels earned no margin to live in"


def test_the_barbs_note_rides_only_when_the_page_names_it(sandboxed):
    win, routed = sandboxed
    assert win._keep_globe_print(_bundle(barb_note="850 mb wind (kt)"),
                                 "x", "Global")
    assert win._keep_globe_print(_bundle(barb_note=""), "x", "Global")
    assert len(routed) == 2


def test_a_specless_page_still_composes(sandboxed):
    win, routed = sandboxed
    path = win._keep_globe_print(_bundle(spec=None), "x", "Global")
    assert path and os.path.isfile(path)
    assert routed


def test_a_rotten_bundle_hands_back_the_wheel(sandboxed):
    win, routed = sandboxed
    assert win._keep_globe_print({"png": "data:image/png;base64,!!"},
                                 "x", "Global") is None
    assert not routed, "a failed compose must not route anything"


# ---------------------------------------------------------------------------
# the routing between them
# ---------------------------------------------------------------------------
class _Page:
    def __init__(self, answers):
        self.answers = answers      # substring -> value handed to cb
        self.asked = []

    def runJavaScript(self, js, cb=None):
        self.asked.append(js)
        if cb is None:
            return
        for frag, val in self.answers.items():
            if frag in js:
                cb(val)
                return
        cb(None)


class _Web:
    def __init__(self, page):
        self._page = page

    def page(self):
        return self._page

    def isVisible(self):
        return True

    def grab(self):
        return None       # the raw road's last resort; None is handled


def _panel(win, answers):
    p = fb_mapwin.MesoPanel(win, win._mapwin_script, lambda *a: None)
    p._globe_web = _Web(_Page(answers))
    return p


def test_a_print_answer_reaches_the_composer(win, monkeypatch, tmp_path):
    got = []
    monkeypatch.setattr(
        win, "_keep_globe_print",
        lambda b, label, where: got.append((b["title"], label))
        or str(tmp_path / "ok.png"))
    p = _panel(win, {"FB_PRINT": json.dumps(_bundle(title="T"))})
    try:
        p._globe_printed(json.dumps(_bundle(title="T")), "lbl")
        assert got == [("T", "lbl")]
        assert "Minimal plate" in p.status.text()
    finally:
        p.deleteLater()


def test_no_print_entry_falls_back_to_raw_pixels(win, monkeypatch):
    monkeypatch.setattr(win, "_keep_globe_print",
                        lambda b, label, where: None)
    p = _panel(win, {})
    try:
        p._globe_printed(None, "lbl")
        assert any("fbExportPNG" in js for js in p._globe_web.page().asked), (
            "an old page without FB_PRINT no longer reaches the raw road")
    finally:
        p.deleteLater()


def test_a_declined_compose_falls_back_to_raw_pixels(win, monkeypatch):
    monkeypatch.setattr(win, "_keep_globe_print",
                        lambda b, label, where: None)
    p = _panel(win, {})
    try:
        p._globe_printed(json.dumps(_bundle()), "lbl")
        assert any("fbExportPNG" in js for js in p._globe_web.page().asked)
    finally:
        p.deleteLater()


def test_the_preview_road_asks_for_the_print_first(win):
    p = _panel(win, {})
    try:
        p._keep_globe_preview("lbl")
        asked = p._globe_web.page().asked
        assert asked and "FB_PRINT" in asked[0], (
            "the branded road is no longer tried first")
    finally:
        p.deleteLater()
