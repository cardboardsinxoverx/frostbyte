"""What the globe shows of the MEASURED world, and at what zoom.

Evan, looking at a world frame with none of either on it: "i'd like to be
able to see a reasonable amount of metars from the furthest zoom, as well as
state boundaries. just make the metars that you see plotted get more specific
and clear out with zooming."

THE RULES THESE PIN.

1. The stations are on the map at EVERY zoom. They used to appear only
   inside 45 degrees of longitude, so a hemisphere showed none at all.

2. What changes with the zoom is the PLOT, not the layer. Coarsest first:
   the sky-cover disc alone, then the wind barb, then the numbers, then the
   altimeter. Each tier stops drawing what there is no room to read.

3. The count on screen stays bounded. The declutter is screen-space, so
   zooming reveals density instead of soup -- and its cell is sized for what
   the tier actually draws, which is the part that made a world frame
   possible: a cell sized for a full station model shows a dozen stations
   across a hemisphere, and withholding the layer looked like the same
   answer.

4. States and provinces are drawn at every zoom too, faint where the frame
   is wide. Fading is the answer to "an admin-1 mesh over a hemisphere is
   noise"; withholding it is not.

Driven under node, the way test_globe_draw and test_globe_zoom drive the
viewer.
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

# One synthetic station every few degrees over the whole globe: denser than
# the real METAR net at sea and thinner than it over CONUS, which is what
# makes it a fair test of the DECLUTTER rather than of any one basin.
N_OBS = 4000


def _node():
    return shutil.which("node") or shutil.which("nodejs")


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    import random
    rng = random.Random(11)
    gx, gy = np.meshgrid(np.arange(-180.0, 180.0, 2.0),
                         np.arange(-80.0, 80.0, 2.0))
    u = np.full(gx.shape, 18.0)
    obs = []
    for i in range(N_OBS):
        obs.append({"lon": round(rng.uniform(-179.0, 179.0), 2),
                    "lat": round(rng.uniform(-70.0, 70.0), 2),
                    "k": "metar", "id": "K%03d" % (i % 1000),
                    "t": 70.0, "d": 55.0, "wd": 240, "ws": 12,
                    # a ceiling and an altimeter that cannot be mistaken
                    # for each other: both print as three digits (fmtCeil
                    # "250", fmtAltim 29.92 -> "992"), and the tier test
                    # turns on telling them apart
                    "sky": 4, "c": 250, "v": 10.0, "a": 29.92,
                    "fltcat": "VFR"})
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="Global",
                         source="fixture", step_deg=2.0, obs=obs)
    out = tmp_path_factory.mktemp("stations")
    return fb_meso_web.emit(str(out), "stations", [t],
                            meta={"title": "Stations", "source": "fixture",
                                  "valid": "09 Sep 2026 09Z"})


def _run(page, script, width=1560, height=760):
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 64; this.height = 64;
      Object.defineProperty(this, 'src', {set: function () {
        if (self.onload) self.onload();
      }});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    /* One frame at a named box, censused. `discs` counts the sky-cover
       circle rather than every arc: drawSkyCover lays a base circle and a
       cloud wedge, so arcs alone would double-count a partly cloudy
       station and not a clear one. */
    function at(w, e, s, n) {
      r.window.FB_AIM(w, e, s, n);
      r.el('cv')._ctx.ops.length = 0;
      var b = r.window.FB_BENCH(1);
      var ops = r.ops('cv');
      var txt = ops.filter(o => o.op === 'fillText')
                   .map(o => String(o.args[0]));
      return {
        span: Math.round(b.span),
        discs: ops.filter(o => o.op === 'arc'
                          && Math.abs(o.args[2] - 5.5) < 1e-6).length,
        barbs: ops.filter(o => o.op === 'stroke'
                          && String(o.stroke) === '#0b0f14').length,
        ids: txt.filter(t => /^K\\d{3}$/.test(t)).length,
        temps: txt.filter(t => t === '70').length,
        ceil: txt.filter(t => t === '250').length,
        alt: txt.filter(t => t === '992').length,
        states: ops.filter(o => o.op === 'stroke'
                           && /^rgba\\(31,196,232/.test(String(o.stroke))),
      };
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           script)
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_stations_are_on_the_map_at_the_furthest_zoom(page):
    """The regression this whole file exists for: a world frame used to
    carry none, because the layer was gated on a zoom rather than its plot
    being sized for one."""
    got = _run(page, """
      console.log(JSON.stringify({world: at(-180, 180, -85, 85)}));
    """)
    w = got["world"]
    assert w["span"] >= 300, "the fixture did not open on a world frame"
    assert w["discs"] > 100, "a hemisphere of measured weather drew nothing"
    assert w["ids"] == 0 and w["temps"] == 0, \
        "a world frame drew numbers it has no room for"


def test_the_plot_gets_more_specific_as_the_frame_narrows(page):
    """Disc, then barb, then the numbers, then the altimeter. Each tier is
    a superset of the one outside it -- nothing that was readable stops
    being drawn on the way in."""
    got = _run(page, """
      console.log(JSON.stringify({
        world: at(-180, 180, -85, 85),
        basin: at(-140, -40, 10, 60),
        region: at(-110, -70, 25, 50),
        sector: at(-95, -80, 33, 43),
        local: at(-88, -84, 35, 38)}));
    """)
    world, basin = got["world"], got["basin"]
    region, sector, local = got["region"], got["sector"], got["local"]
    assert world["span"] > basin["span"] > region["span"] > sector["span"] \
        > local["span"], [got[k]["span"] for k in got]
    # the coarse end: discs, and nothing that needs reading
    for coarse in (world, basin):
        assert coarse["discs"] > 50 and coarse["ids"] == 0
    # ...the numbers arrive with the sector
    assert sector["ids"] > 0 and sector["temps"] > 0 and sector["ceil"] > 0
    assert sector["alt"] == 0, "the altimeter is a one-station-at-a-time read"
    # ...and the altimeter last of all
    assert local["alt"] > 0, "the tightest zoom still withheld the altimeter"
    assert local["ids"] > 0 and local["temps"] > 0


def test_the_count_on_screen_stays_bounded_however_far_out(page):
    """Screen-space declutter: the frame carries about as many stations at
    every zoom, and what changes is which ones and how much each says. A
    count that ran away with the zoom would be the soup this replaced."""
    got = _run(page, """
      console.log(JSON.stringify({
        world: at(-180, 180, -85, 85),
        basin: at(-140, -40, 10, 60),
        region: at(-110, -70, 25, 50),
        sector: at(-95, -80, 33, 43)}));
    """)
    counts = [got[k]["discs"] for k in ("world", "basin", "region", "sector")]
    assert all(c < 1200 for c in counts), counts
    # ...and the tightest frames thin out rather than piling up: the cell
    # grows with the plot in it
    assert got["sector"]["discs"] < got["world"]["discs"], counts


def test_the_states_are_drawn_at_every_zoom_and_fade_when_the_frame_is_wide(
        page):
    """Fading is the answer to "an admin-1 mesh over a hemisphere is
    noise". Withholding it was the old one, and it left a world frame with
    no state lines at all."""
    got = _run(page, """
      console.log(JSON.stringify({
        world: at(-180, 180, -85, 85),
        sector: at(-95, -80, 33, 43)}));
    """)
    def alphas(rows):
        out = []
        for o in rows:
            a = str(o["stroke"]).rstrip(")").split(",")[-1]
            out.append(round(float(a), 3))
        return out

    world = alphas(got["world"]["states"])
    sector = alphas(got["sector"]["states"])
    assert world, "a world frame drew no state boundaries"
    assert sector, "a sector frame drew no state boundaries"
    assert min(world) < min(sector), (world, sector)
