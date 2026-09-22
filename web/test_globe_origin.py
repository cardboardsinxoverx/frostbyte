"""AIR-MASS ORIGIN on the globe: does the viewer actually DRAW the two channels?

WHY THIS TEST EXISTS AND WHAT IT CATCHES. The globe is data, not pictures --
Python computes and the browser draws -- so a wire channel and its renderer are
in two different languages in two different files, and nothing connects them
but a string. A channel the viewer never unpacks ships megabytes of JSON onto
a 25 MB page and draws nothing, with no error anywhere. That is exactly the
failure the first real build of this product hit from the other side:
fb_boxfcst.advance grew a 'boluses' key, trajectories() did not, and the
builder's own soft-fail turned the KeyError into one line of log saying
"trails skipped" -- a page that built clean, exited 0, and had no trajectories
on it.

So this runs the emitted page through gui_web/fb_headless.js, which records
every canvas op, and CENSUSES the marks. Not a screenshot: a screenshot of a
globe is a judgement call about a sphere, while "were 40 trails stroked in the
warm colour and 6 codes filled as text" is a number.

The fixture is synthetic on purpose. A real build needs two GRIB levels and
about fifty seconds of trajectory integration; the question here is whether
the renderer honours the wire, and a tile written by hand answers it
deterministically and in a second.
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
import shutil
import subprocess

import numpy as np
import pytest

import fb_boxology as bx
import fb_meso_web

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")

# The fixture's own census targets, so the assertions below read as counts
# rather than as magic numbers.
N_WARM, N_COLD = 7, 5
CODES = ["cP", "mP", "cT", "mT", "mA", "cPk"]
TIE_GOLD = "#FFE9A8"
CASE = "#0A141D"


def _node():
    return shutil.which("node") or shutil.which("nodejs")


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """A world tile carrying hand-written trails and air-mass codes."""
    gx, gy = np.meshgrid(np.arange(-180.0, 180.0, 2.0),
                         np.arange(-80.0, 80.0, 2.0))
    thk = 540.0 + 30.0 * np.cos(np.radians(gy))

    trails = []
    for k in range(N_WARM + N_COLD):
        warm = k < N_WARM
        lon0 = -120.0 + 6.0 * k
        # A short poleward-tilted path in mid-latitudes, well inside the
        # aimed box so nothing is clipped off the frame.
        pts = [[lon0 + 1.4 * j, 40.0 + 0.8 * j] for j in range(6)]
        trails.append({"color": bx.WARM_COLOR if warm else bx.COLD_COLOR,
                       "boluses": (1.6 if warm else -1.6), "pts": pts})

    amlabels = []
    for k, code in enumerate(CODES):
        lon = -110.0 + 14.0 * k
        amlabels.append({"lon": lon, "lat": 52.0, "txt": code,
                         # every other one modifies, and ties to its neighbour
                         "mod": bool(k % 2 == 0),
                         "tie": ([[lon + 6.0, 50.0]] if k % 2 == 0 else [])})

    t = fb_meso_web.tile(gx, gy, None, None, name="Global", source="fixture",
                         field=thk,
                         fmeta={"label": "1000-500 mb Thickness (dam)",
                                "lo": 474.0, "hi": 600.0,
                                "ramp": [[40, 60, 120], [200, 90, 70]],
                                "ticks": [474.0, 540.0, 600.0]},
                         trails=trails, amlabels=amlabels, step_deg=2.0)
    out = tmp_path_factory.mktemp("origin")
    return fb_meso_web.emit(str(out), "boxorigin", [t],
                            meta={"title": "Global Air-Mass Origin",
                                  "source": "fixture",
                                  "valid": "18 Sep 2026 00Z"})


def _census(page, w, e, s, n, width=1560, height=760, layers=True):
    """Aim the globe at one box and count what got drawn in that frame.

    ``layers`` switches the two AIR-MASS ORIGIN overlays ON through the page's
    own FB_LAYER road -- the same one the Qt panel drives -- because they are
    layers on the thickness page now and default OFF. Pass False to census a
    frame with them off, which is what a page nobody asked should look like.
    """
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
    r.window.FB_LAYER && r.window.FB_LAYER('trails', %s);
    r.window.FB_LAYER && r.window.FB_LAYER('aml', %s);
    r.window.FB_AIM(%f, %f, %f, %f);
    /* Clear before the censused frame: the recorder accumulates every op
       since load, and the load frame would be counted twice. */
    r.el('cv')._ctx.ops.length = 0;
    r.window.FB_BENCH(1);
    const ops = r.ops('cv');
    const txt = ops.filter(o => o.op === 'fillText')
                   .map(o => String(o.args[0]));
    console.log(JSON.stringify({
      warm: ops.filter(o => o.op === 'stroke'
                        && String(o.stroke).toUpperCase() === %s).length,
      cold: ops.filter(o => o.op === 'stroke'
                        && String(o.stroke).toUpperCase() === %s).length,
      case_: ops.filter(o => o.op === 'stroke'
                         && String(o.stroke).toUpperCase() === %s).length,
      gold: ops.filter(o => o.op === 'stroke'
                        && String(o.stroke).toUpperCase() === %s).length,
      heads: ops.filter(o => o.op === 'fill').length,
      codes: txt.filter(t => %s.indexOf(t) >= 0).length,
      boluses: txt.filter(t => /^[+-]\\d\\.\\d$/.test(t)).length,
      dashes: ops.filter(o => o.op === 'setLineDash').length
    }));
    """ % (json.dumps(HEADLESS), json.dumps(page), width, height,
           'true' if layers else 'false', 'true' if layers else 'false',
           w, e, s, n,
           json.dumps(bx.WARM_COLOR.upper()), json.dumps(bx.COLD_COLOR.upper()),
           json.dumps(CASE.upper()), json.dumps(TIE_GOLD.upper()),
           json.dumps(CODES))
    p = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                       timeout=300)
    if p.returncode != 0:
        pytest.fail("headless run failed:\n" + (p.stderr or "")[-3000:])
    return json.loads(p.stdout.strip().splitlines()[-1])


def test_the_trails_are_drawn_in_the_boxologys_own_colors(page):
    """THE test. A wire channel the viewer never unpacks draws nothing."""
    c = _census(page, -140.0, -40.0, 25.0, 65.0)
    assert c["warm"] >= N_WARM, (
        f"only {c['warm']} warm trails stroked, expected {N_WARM}")
    assert c["cold"] >= N_COLD, (
        f"only {c['cold']} cold trails stroked, expected {N_COLD}")
    # Each trail is cased before it is coloured, or it vanishes over the fill.
    assert c["case_"] >= N_WARM + N_COLD


def test_every_trail_carries_a_head(page):
    """Which way the air is going is this page's whole point.

    The head is a filled triangle, so counting fills counts heads -- there is
    nothing else on a trails frame that fills.
    """
    c = _census(page, -140.0, -40.0, 25.0, 65.0)
    assert c["heads"] >= N_WARM + N_COLD, (
        f"{c['heads']} filled heads for {N_WARM + N_COLD} trails")


def test_the_bolus_count_appears_only_when_there_is_room_to_read_it(page):
    """Zoomed out it would be confetti over a whole hemisphere."""
    close = _census(page, -125.0, -85.0, 33.0, 53.0)      # 40 deg of view
    wide = _census(page, -180.0, 180.0, -80.0, 80.0)      # the planet
    assert close["boluses"] > 0, "no bolus counts at 40 degrees of view"
    assert wide["boluses"] == 0, (
        f"{wide['boluses']} bolus counts on a whole-planet view")


def test_the_air_mass_codes_are_drawn_as_text(page):
    """`marks` could not carry these: it quantizes to a number, and an
    air-mass code is 'mTw'. Which is why amlabels exists."""
    c = _census(page, -140.0, -20.0, 35.0, 70.0)
    assert c["codes"] >= len(CODES) - 1, (
        f"only {c['codes']} of {len(CODES)} air-mass codes drawn")


def test_a_modifying_air_mass_is_tied_to_its_partner_in_gold(page):
    """The tie says "these are one air mass". Gold, and headless -- an
    anticyclone modifies in opposite directions on opposite flanks, so a line
    that merely CONNECTS cannot be read backwards."""
    c = _census(page, -140.0, -20.0, 35.0, 70.0)
    assert c["gold"] >= 3, f"only {c['gold']} gold ties for 3 modifying codes"


def test_the_trails_are_solid_and_the_ties_are_not(page):
    """The dashed families on this page are the thickness contours. A
    trajectory drawn dashed reads as a contour, which is why the trails ride
    their own channel instead of tlines."""
    import re
    html = open(os.path.join(HERE, "gui_web", "meso_globe.html")).read()
    i = html.index("AIR-MASS ORIGIN's trails")
    j = html.index("Bergeron codes", i)
    trail_block = html[i:j]
    assert "setLineDash" not in trail_block, "the trails must not be dashed"
    tie_block = html[j:html.index("jet streak rings", j)]
    assert "setLineDash" in tie_block, "the modification tie is dashed"
    # ...and the bolus label sets its own font rather than inheriting one that
    # shrinks with the view.
    assert re.search(r'ctx\.font\s*=\s*"bold 11px', trail_block)


def test_the_overlays_default_off_and_draw_nothing_until_switched(page):
    """They are LAYERS on the thickness page now, not a product.

    So an untouched page has to come back with the field and none of this on
    it -- the thickness globe as it always was. The rack switch is what asks.
    """
    off = _census(page, -140.0, -40.0, 25.0, 65.0, layers=False)
    assert off["warm"] == 0 and off["cold"] == 0, "trails drew unasked"
    assert off["codes"] == 0, "air-mass codes drew unasked"
    assert off["gold"] == 0, "modification ties drew unasked"
    on = _census(page, -140.0, -40.0, 25.0, 65.0, layers=True)
    assert on["warm"] >= N_WARM and on["codes"] >= len(CODES) - 1, \
        "the switch does not reach the draw"


def test_the_rack_shows_a_switch_only_where_the_payload_carries_one(page):
    """CATEGORIES' rule, on the viewer's side: a page nobody handed trails
    gets no switch, not a dead one."""
    html = open(os.path.join(HERE, "gui_web", "meso_globe.html")).read()
    i = html.index("AIR-MASS ORIGIN, on the pages that carry it")
    blk = html[i:html.index("only where an instrument has actually pushed", i)]
    assert "if (nTrl)" in blk and "if (nAml)" in blk
    # the bolus count is the trails' own setting, not a third layer
    assert "if (nTrl && LY.trails)" in blk
