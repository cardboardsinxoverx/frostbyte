"""ONE PRODUCT, ONE PICTURE: the globe's two renderers asked about the same
ground, in a real engine.

WHY THIS FILE EXISTS. gui_web/meso_globe.html draws every field twice. The
pre-blended WORLD SHEET (composite) serves the world-scale globe and every
frame of a drag, spin or wheel burst; the VALUE SAMPLER (fieldRGBA) serves the
settled frame once the disc passes FINE_PPD. "The map shows something
different when I zoom" has now been three separate bugs (2026-08-29,
2026-09-17, 2026-09-18), and the third one sat in the tree for three weeks
with the whole suite green:

    The thermodynamic and wind-shear families ship their Global tile
    NORTH-FIRST (GFS's native descending latitude axis; the extent reads
    [.., .., 90, -90]). paintField painted it bottom-up as if row 0 were the
    south edge, and the sheet then leaned on a negative drawImage height to
    "flip it right way up" -- which no browser does: a negative destination
    rect is normalized and the image is drawn as it is. So 36 products were
    mirrored about the equator at world scale and on every drag frame, and
    right way up on the settled zoomed frame. The Caribbean's effective
    shear was painted off the coast of Peru.

Nothing caught it because nothing in the suite looks at PIXELS. fb_headless.js
records canvas calls under node; it cannot know which way up an image landed,
and it happily records a negative height. So this file does what the reader
does: it opens the baked page in QtWebEngine (offscreen, a subprocess, no
launcher -- about 5 s and well under 1 GB) and asks the page's own
window.FB_TWO(lon, lat) what EACH renderer paints at a point, plus what the
data says is there.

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

# Blue -> red, two stops: a linear ramp, so blending two VALUES (what the
# value sampler does across a feather) and blending their two COLOURS (what
# the sheet's alpha feather does) are the same arithmetic, and the two
# renderers can be held to one number at a seam.
RAMP = [[0, 0, 255], [255, 0, 0]]
LO, HI = 20.0, 80.0

# The thickness page's two CATEGORICAL layers, with the metas
# fb_meso_global.build_thickness_tile ships: the precip-rate wash (a band
# index per node, 0 dry, 1..7 the ladder, 8 the over colour, one alpha) and
# boxology (a signed band per node, alpha deepening with the band).
PCP_META = {"levels": [0.2, 0.5, 1, 2, 4, 8, 16, 32],
            "colors": ["#9BE29B", "#4FCB4F", "#1FA81F", "#F7F754",
                       "#F7B32B", "#EE5A2A", "#C21F1F"],
            "over": "#7A0F0F", "alpha": 0.9}
BOX_META = {"warm": "#FF4536", "cold": "#2E7DFF",
            "alpha": [0.22, 0.31, 0.4, 0.49, 0.58, 0.67, 0.75, 0.82]}


def _fmeta():
    # alpha 1.0: the fixture page carries no relief, so an opaque fill is
    # what makes "fill over ground" the same colour on both roads
    return {"label": "Effective Bulk Shear (kt)", "lo": LO, "hi": HI,
            "ramp": RAMP, "alpha": 1.0}


def _world(order, field_of, fmeta=None, lons=None, pcp_of=None, box_of=None,
           step=1.0):
    """A 1-degree world tile whose rows run `order` ("north" = descending
    latitude, the thermodynamic stack; "south" = ascending, the upper-air
    families). `field_of(gx, gy)` is written in GEOGRAPHY, so the same
    weather comes out whichever way up the array is -- and so are `pcp_of`
    and `box_of`, the thickness page's two categorical layers. `lons` and
    `step` are for the dateline tests, whose whole subject is a longitude
    axis that is not -180..180 at one degree."""
    lats = np.linspace(90, -90, 181) if order == "north" \
        else np.linspace(-90, 90, 181)
    gx, gy = np.meshgrid(np.linspace(-180, 180, 361) if lons is None
                         else lons, lats)
    layers = {}
    if pcp_of is not None:
        layers.update(pcp=pcp_of(gx, gy), pcp_meta=PCP_META)
    if box_of is not None:
        layers.update(box=box_of(gx, gy), box_meta=BOX_META)
    t = fb_meso_web.tile(gx, gy, None, None, name="Global",
                         field=field_of(gx, gy), fmeta=fmeta or _fmeta(),
                         step_deg=step, **layers)
    assert (t["extent"][2] > t["extent"][3]) == (order == "north"), (
        "the fixture no longer reproduces a %s-first tile" % order)
    return t


_DRIVER = r'''
import json, os, sys
try:
    from PyQt6.QtWebEngineWidgets import QWebEngineView    # before QApplication
    from PyQt6.QtWidgets import QApplication
    from PyQt6.QtCore import QUrl, QTimer, QEventLoop
except Exception as e:                                      # noqa: BLE001
    print("no QtWebEngine: %s" % e)
    sys.exit(77)

page, asks = sys.argv[1], json.loads(sys.argv[2])
width, height = int(sys.argv[3]), int(sys.argv[4])
app = QApplication(["fb-two"])
view = QWebEngineView()
view.resize(width, height)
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


view.load(QUrl.fromLocalFile(os.path.abspath(page)))
for _ in range(600):
    spin(50)
    if js("!!(window.FB_TWO && window.FB_SHEET && window.FB_SHEET())"):
        break
else:
    print("the page never came up")
    sys.exit(3)
# long enough for the relief to decode and its gray array to be built (the
# sheet stands in until then), and for the redraw that follows
spin(1500)
out = []
for a in asks:
    if isinstance(a, str):
        out.append(json.loads(js("JSON.stringify(%s)" % a)))
    else:
        out.append(json.loads(js("JSON.stringify(FB_TWO(%r, %r))" % tuple(a))))
print("TWO " + json.dumps(out))
'''

# The Mesoanalysis tab's globe pane as Evan reads it: docked under the
# controls on a 1080p screen. The fitted disc is R = 0.46 * 605 = 278 px,
# 3.09 px/deg -- the number the 4 px/deg floor never looked at.
DOCKED = (1543, 605)


def _two(tmp_path, tiles, asks, size=(1200, 700), meta=None):
    """Bake `tiles`, open the page in a real engine at `size`, and answer
    each ask: a (lon, lat) pair is put to FB_TWO, a string is a JS
    expression evaluated on the page."""
    page = fb_meso_web.emit(str(tmp_path), "two", tiles,
                            meta=dict({"title": "two renderers"},
                                      **(meta or {})))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    env.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")
    run = subprocess.run([sys.executable, "-c", _DRIVER, page,
                          json.dumps(asks), str(size[0]), str(size[1])],
                         capture_output=True, text=True, timeout=240, env=env)
    if run.returncode == 77:
        pytest.skip(run.stdout.strip())
    lines = [ln for ln in run.stdout.splitlines() if ln.startswith("TWO ")]
    assert run.returncode == 0 and lines, (run.returncode, run.stdout[-2000:],
                                           run.stderr[-2000:])
    return json.loads(lines[-1][len("TWO "):])


def _filled(px):
    """Does this pixel wear the FIELD? The ramp runs blue to red and never
    through gray; the page's ground and background are near-neutral."""
    return bool(px) and px[3] > 0 and (abs(px[0] - px[1])
                                       + abs(px[1] - px[2])) > 60


def _near(a, b, tol):
    return all(abs(int(x) - int(y)) <= tol for x, y in zip(a[:3], b[:3]))


@pytest.mark.parametrize("order", ["north", "south"])
def test_both_renderers_put_the_field_where_the_data_has_it(tmp_path, order):
    """A patch of 60 kt shear over the Caribbean and nothing else on Earth.
    Both renderers must paint it THERE -- and neither may paint it at the
    mirrored latitude off Peru, which is where the world sheet put it for
    every north-first product while the zoomed frame had it right. Run for
    both row orders: the fix turns a north-first tile over at the door, and
    a fix that broke the south-first families would be the same bug with
    the other 44 products."""
    def caribbean(gx, gy):
        f = np.full(gx.shape, np.nan)
        f[(gx >= -90) & (gx <= -60) & (gy >= 5) & (gy <= 25)] = 60.0
        return f

    here, mirror = _two(tmp_path, [_world(order, caribbean)],
                        [(-75.0, 15.0), (-75.0, -15.0)])
    assert here["data"] == pytest.approx(60.0, abs=0.5), here
    assert mirror["data"] is None, mirror
    assert _filled(here["sheet"]), (
        "the WORLD SHEET has no fill where the data is (%s-first tile): %r"
        % (order, here))
    assert _filled(here["value"]), (
        "the VALUE sampler has no fill where the data is: %r" % (here,))
    assert not _filled(mirror["sheet"]), (
        "the WORLD SHEET painted the field MIRRORED ABOUT THE EQUATOR "
        "(%s-first tile) -- a negative drawImage height does not flip: %r"
        % (order, mirror))
    assert not _filled(mirror["value"]), mirror
    assert _near(here["sheet"], here["value"], 12), (
        "one product, two colours: %r" % (here,))


def test_a_north_first_gradient_reads_the_same_on_both_roads(tmp_path):
    """Not just "is there fill": a field that rises with latitude, 25 kt at
    60S to 75 kt at 60N. A mirrored sheet paints the right KIND of thing
    everywhere and the wrong VALUE everywhere, which a presence test cannot
    see."""
    def ramped(gx, gy):
        return 50.0 + gy * (25.0 / 60.0)

    asks = [(10.0, la) for la in (-50.0, -25.0, 0.0, 25.0, 50.0)]
    got = _two(tmp_path, [_world("north", ramped)], asks)
    for (lo, la), g in zip(asks, got):
        assert g["data"] == pytest.approx(50.0 + la * 25.0 / 60.0, abs=0.6), g
        assert _near(g["sheet"], g["value"], 12), (
            "at %+.0f deg the sheet and the sampler disagree: %r" % (la, g))
    # and it really is a gradient the right way up: red grows northward
    reds = [g["sheet"][0] for g in got]
    assert reds == sorted(reds) and reds[-1] - reds[0] > 80, reds


def test_an_inset_feathers_into_a_north_first_base(tmp_path):
    """featherEdges read e[2]/e[3] as south/north, so under a NORTH-first
    base it found no tile beneath the CONUS inset on any thermodynamic or
    shear product, and the inset was pasted on with a hard edge -- on both
    roads. A third of a degree inside the inset's west edge the map is
    mostly the base (weight 0.3/1.5), on both roads, and the two agree."""
    base = _world("north", lambda gx, gy: np.full(gx.shape, 30.0))
    lon = np.arange(-125.0, -66.0 + 0.5, 0.5)
    lat = np.arange(24.0, 50.0 + 0.5, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    inset = fb_meso_web.tile(gx, gy, None, None, name="CONUS",
                             field=np.full(gx.shape, 70.0), fmeta=_fmeta(),
                             step_deg=0.5)
    seam, core = _two(tmp_path, [base, inset],
                      [(-124.7, 37.0), (-100.0, 37.0)])
    assert core["tile"] == "CONUS" and core["data"] == pytest.approx(70.0,
                                                                     abs=0.5)
    # ramp(70) is red-heavy, ramp(30) blue-heavy; 0.2 of the way from base
    # to inset is still blue-heavy
    assert core["value"][0] > core["value"][2], core
    for road in ("sheet", "value"):
        px = seam[road]
        assert px[2] > px[0], (
            "no feather on the %s road: the inset's edge is pasted hard "
            "over a north-first base: %r" % (road, seam))
    assert _near(seam["sheet"], seam["value"], 30), seam


def test_the_sheet_puts_a_node_where_the_sampler_does(tmp_path):
    """A tile's picture is one pixel per grid NODE, and a node is a point:
    the pixel CENTRES belong on the extent's edges. The sheet stretched the
    picture edge to edge across the box instead, which squeezes the field
    toward the tile's middle -- nothing at the centre, half a cell at the
    rim -- so far from the centre the drag frame and the settled frame sat
    a fraction of a cell apart and the fill slid on release. A 30 -> 70 kt
    step between the 150E and 151E nodes of a 1-degree world tile: the old
    blit had it 0.42 deg west of where the sampler reads it, which at the
    step's midpoint is a red pixel against a purple one."""
    def step(gx, gy):
        return np.where(gx >= 150.5, 70.0, 30.0)

    asks = [(150.25, 10.0), (150.5, 10.0), (150.75, 10.0)]
    got = _two(tmp_path, [_world("north", step)], asks)
    for (lo, la), g in zip(asks, got):
        assert _near(g["sheet"], g["value"], 30), (
            "at %.2fE the sheet and the sampler are not reading the same "
            "ground: %r" % (lo, g))
    # and the step is where the data has it: blue-heavy before the
    # midpoint, red-heavy after it, on BOTH roads
    for road in ("sheet", "value"):
        assert got[0][road][2] > got[0][road][0], (road, got[0])
        assert got[2][road][0] > got[2][road][2], (road, got[2])


def _gray_relief():
    """A small world relief as the payload carries it: a grayscale picture
    in a data URL, darker toward the south so a flipped or missing ground
    is a different number."""
    import base64
    import io
    from PIL import Image
    h, w = 90, 180
    rows = np.linspace(200, 60, h).astype("uint8")       # row 0 is NORTH
    img = Image.fromarray(np.repeat(rows[:, None], w, axis=1), mode="L")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return {"relief": "data:image/png;base64,"
                      + base64.b64encode(buf.getvalue()).decode("ascii"),
            "relief_extent": [-180.0, 180.0, -90.0, 90.0]}


def test_the_docked_pane_opens_on_the_value_sampler(tmp_path):
    """THE PANE EVAN READS. The crossover was a 4 px/deg floor reasoned off
    a 1600x900 pane; docked in the Mesoanalysis tab the globe gets 1543x605,
    the fitted disc is 3.09 px/deg, and the view the page OPENS on was the
    world sheet's every time -- the averaged picture, one wheel notch away
    from a different one. Open that pane and ask which renderer drew it.

    With a relief on the page, so the hand-off is exercised as well: the
    sheet stands in while the ground's gray array is built, then the
    sampler takes over WITH terrain -- a masked node inside the tile reads
    as ground on both roads, the same ground."""
    def caribbean(gx, gy):
        f = np.full(gx.shape, np.nan)
        f[(gx >= -90) & (gx <= -60) & (gy >= 5) & (gy <= 25)] = 60.0
        return f

    drew, bare = _two(tmp_path, [_world("north", caribbean)],
                      ["FB_PATH()", (20.0, -30.0)],
                      size=DOCKED, meta=_gray_relief())
    assert 2.5 < drew["ppd"] < 4.0, (
        "the fixture is no longer the docked pane's opening view -- about "
        "3 px/deg, the stretch the old 4 px/deg floor handed to the sheet: "
        "%r" % (drew,))
    assert drew["path"] == "value", (
        "the docked pane's opening view is drawn by the %s renderer -- the "
        "crossover is sized for a pane nobody is reading again: %r"
        % (drew["path"], drew))
    # 30S on a relief running 200 (north) -> 60 (south): about 107
    for road in ("sheet", "value"):
        px = bare[road]
        assert px is not None and abs(px[0] - px[1]) <= 3 \
            and abs(px[1] - px[2]) <= 3, (road, bare)
        assert 85 <= px[0] <= 130, (
            "the %s road's ground under a masked node is not the relief: %r"
            % (road, bare))
    assert _near(bare["sheet"], bare["value"], 12), bare


# ---- the thickness page's categorical layers, on BOTH roads ---------------
# fieldRGBA has always composited the precip-rate wash and (behind the
# Boxology switch) the advection boxes over the ground-blended fill. The world
# sheet never carried either, so on the thickness globe the weather itself --
# "where it is actually raining" -- went out the moment a drag started and
# came back on release. Same complaint as every test above, one more layer.

def _thickness_fmeta():
    """The thickness chart's own 0.60 fill alpha. Over a relief that makes
    the ORDER the layers go down in a number: fill*fa + ground*(1-fa), THEN
    the boxes, THEN the rain. Rain blended into the fill before the ground
    went under it would be 28 counts redder than this."""
    return dict(_fmeta(), label="1000-500 mb Thickness (dam)", alpha=0.6)


def _block(gx, gy, w, e, s, n):
    return (gx >= w) & (gx <= e) & (gy >= s) & (gy <= n)


def _flat50(gx, gy):
    return np.full(gx.shape, 50.0)          # ramp(50): purple, R == B


def _rain(gx, gy):
    """Band 3 (green) over Australia's longitudes, SOUTH of the equator only
    so a mirrored layer is a miss; the over colour in the South Atlantic;
    band 1 inside the warm box below, to pin which of the two lands last."""
    p = np.zeros(gx.shape, dtype="uint8")
    p[_block(gx, gy, 100, 140, -40, -10)] = 3
    p[_block(gx, gy, -40, -10, -40, -10)] = 8
    p[_block(gx, gy, -90, -70, 30, 40)] = 1
    return p


def _boxes(gx, gy):
    b = np.zeros(gx.shape, dtype="int16")
    b[_block(gx, gy, -100, -60, 20, 50)] = 3        # warm, alpha 0.40
    b[_block(gx, gy, 20, 60, 20, 50)] = -5          # cold, alpha 0.58
    return b


def _rainy(px):
    return bool(px) and px[1] > px[0] + 60 and px[1] > px[2] + 60


@pytest.mark.parametrize("order", ["south", "north"])
def test_the_sheet_carries_the_precip_wash(tmp_path, order):
    """Inside a rain band both roads paint the band, the same colour; outside
    it neither does. Both row orders: the layer rides the tile's grid byte for
    byte, so southFirst turns it over with the field, and a sheet that laid a
    north-first tile's rain down unturned would put Australia's weather over
    Japan."""
    tile = _world(order, _flat50, fmeta=_thickness_fmeta(), pcp_of=_rain)
    wet, dry, over, mirror = _two(
        tmp_path, [tile],
        [(120.0, -25.0), (60.0, -25.0), (-25.0, -25.0), (120.0, 25.0)],
        meta=_gray_relief())
    assert _rainy(wet["value"]), (
        "the fixture's rain is not on the VALUE road: %r" % (wet,))
    assert _rainy(wet["sheet"]), (
        "the WORLD SHEET has no precip wash (%s-first tile): every drag "
        "frame of the thickness globe loses the rain: %r" % (order, wet))
    assert _near(wet["sheet"], wet["value"], 12), (
        "the rain is on both roads and not the same colour -- the layers "
        "went down in a different order: %r" % (wet,))
    for name, g in (("dry", dry), ("mirror", mirror)):
        assert not _rainy(g["sheet"]) and not _rainy(g["value"]), (name, g)
        assert _near(g["sheet"], g["value"], 12), (name, g)
    # band n+1 is the OVER colour, not an index off the end of the ladder
    for road in ("sheet", "value"):
        px = over[road]
        assert px[0] > px[1] + 60 and px[0] > px[2] + 60, (road, over)
    assert _near(over["sheet"], over["value"], 12), over


def test_the_sheet_carries_boxology_when_the_switch_is_on(tmp_path):
    """Boxology is the chart's opt-in: off until FB_BOX(true), and the sheet
    has to follow the switch BOTH ways -- it is built once and kept, so a
    switch that does not invalidate it leaves the drag frame showing the
    state the page opened in. Where a box and a rain band overlap the box
    goes down first and the rain over it (the chart's zorder), which at these
    alphas is 57 counts of green apart from the other order."""
    tile = _world("south", _flat50, fmeta=_thickness_fmeta(),
                  pcp_of=_rain, box_of=_boxes)
    warm_pt, cold_pt, both_pt = (-80.0, 25.0), (40.0, 35.0), (-80.0, 35.0)
    off, _on, warm, cold, both, wet, _off, again = _two(
        tmp_path, [tile],
        [warm_pt, "(FB_BOX(true), 1)", warm_pt, cold_pt, both_pt,
         (120.0, -25.0), "(FB_BOX(false), 1)", warm_pt],
        meta=_gray_relief())
    for road in ("sheet", "value"):
        px = off[road]
        assert abs(px[0] - px[2]) <= 12, (
            "boxology is drawn on the %s road with the switch OFF: %r"
            % (road, off))
    assert warm["value"][0] > warm["value"][2] + 40, warm
    assert cold["value"][2] > cold["value"][0] + 40, cold
    for name, g in (("warm box", warm), ("cold box", cold),
                    ("rain over a warm box", both), ("rain", wet)):
        assert _near(g["sheet"], g["value"], 12), (
            "%s: the world sheet and the sampler disagree with the "
            "Boxology switch ON: %r" % (name, g))
    assert _near(again["sheet"], off["sheet"], 4) \
        and _near(again["value"], off["value"], 4), (
        "switching Boxology back OFF left the boxes on a road: %r -> %r"
        % (off, again))


def test_an_insets_rain_lands_inside_its_feather(tmp_path):
    """An inset over a base is laid through its own scratch so its feathered
    edge survives (see composite). Its categorical layers go into that SAME
    scratch, after the ground: at the core the two roads agree, and in the
    feather band the rain thins with the tile it belongs to instead of
    pasting a hard green rectangle back over the handoff."""
    base = _world("south", lambda gx, gy: np.full(gx.shape, 30.0),
                  fmeta=_thickness_fmeta())
    lon = np.arange(-125.0, -66.0 + 0.5, 0.5)
    lat = np.arange(24.0, 50.0 + 0.5, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    inset = fb_meso_web.tile(gx, gy, None, None, name="CONUS",
                             field=np.full(gx.shape, 70.0),
                             fmeta=_thickness_fmeta(), step_deg=0.5,
                             pcp=np.full(gx.shape, 3, dtype="uint8"),
                             pcp_meta=PCP_META)
    core, seam = _two(tmp_path, [base, inset],
                      [(-100.0, 37.0), (-124.7, 37.0)], meta=_gray_relief())
    assert core["tile"] == "CONUS", core
    assert _rainy(core["value"]) and _rainy(core["sheet"]), (
        "the inset's rain is missing from a road: %r" % (core,))
    assert _near(core["sheet"], core["value"], 12), core
    # 0.3 of 1.5 degrees in: four parts base to one part inset on the sheet
    assert not _rainy(seam["sheet"]) and seam["sheet"][2] > seam["sheet"][1], (
        "the inset's rain runs hard to its edge on the world sheet, over "
        "the feather: %r" % (seam,))


# ---- the dateline ----------------------------------------------------------

def test_a_periodic_grid_closes_at_the_dateline(tmp_path):
    """The thermodynamic stack ships GFS's own longitudes folded to
    -179.75..180.0: every meridian ONCE, so the grid is periodic and the cell
    between its last column (180) and its first (-179.75) belongs to nobody.
    Both renderers left it bare -- a quarter-degree seam of background from
    pole to pole on 36 products. Here at 1 degree (-179..180), with 30 kt in
    the 180 column and 70 in the -179 one, so covering the strip is not
    enough: it has to be the interpolation ACROSS the seam, blue at -180
    turning red by -179, on both roads, and the hover has to answer there."""
    def seam(gx, gy):
        return np.where(gx >= 179.5, 30.0, np.where(gx <= -178.5, 70.0, 50.0))

    tile = _world("north", seam, lons=np.arange(-179.0, 180.5, 1.0))
    assert tile["extent"][:2] == [-179.0, 180.0], tile["extent"]
    asks = [(-179.75, 10.0), (-179.5, 10.0), (-179.25, 10.0), (179.5, 10.0)]
    got = _two(tmp_path, [tile], asks)
    for (lo, la), g in zip(asks, got):
        assert g["data"] is not None, (
            "the hover has no answer at %.2f: %r" % (lo, g))
        for road in ("sheet", "value"):
            assert _filled(g[road]), (
                "the %s road is BARE at %.2f, inside a grid that covers "
                "every meridian: %r" % (road, lo, g))
        assert _near(g["sheet"], g["value"], 30), (lo, g)
    for road in ("sheet", "value"):
        reds = [g[road][0] for g in got[:3]]
        assert reds == sorted(reds) and reds[-1] - reds[0] > 50, (
            "the %s road fills the seam but does not interpolate across "
            "it: %r" % (road, reds))


def test_a_grid_with_no_dateline_column_is_closed_across_it(tmp_path):
    """The storm globe's dust tile: -179.75 .. 179.75, a whole planet with NO
    column on the 180th meridian, so the seam is TWO cells wide and there is
    no far column to copy. The pad is the tile's own row read round the seam
    -- here the blend of its two edge columns -- so the strip is covered on
    BOTH sides of the dateline and the field runs straight across it: 40 kt
    in the last column, 60 in the first, rising eastward through the seam on
    both roads."""
    def seam(gx, gy):
        return np.where(gx >= 179.6, 40.0, np.where(gx <= -179.6, 60.0, 50.0))

    tile = _world("south", seam, lons=np.arange(-179.75, 180.0, 0.25),
                  step=0.25)
    assert tile["extent"][:2] == [-179.75, 179.75], tile["extent"]
    assert tile["shape"][1] == 1439, tile["shape"]
    asks = [(179.85, 10.0), (179.97, 10.0), (-179.97, 10.0), (-179.85, 10.0)]
    got = _two(tmp_path, [tile], asks)
    for (lo, la), g in zip(asks, got):
        assert g["data"] is not None, (lo, g)
        for road in ("sheet", "value"):
            assert _filled(g[road]), (
                "the %s road is BARE at %.2f: %r" % (road, lo, g))
        assert _near(g["sheet"], g["value"], 30), (lo, g)
    for road in ("sheet", "value"):
        reds = [g[road][0] for g in got]
        assert reds == sorted(reds) and reds[-1] - reds[0] > 25, (road, reds)
