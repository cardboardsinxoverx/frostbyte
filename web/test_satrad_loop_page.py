"""The globe's overlay wire: one bundle, one repaint, frames in time order.

Evan opened the Satellite & Radar globe, watched the picture change in
steps while he scrolled, and asked whether it was trying to load a loop --
"it changes like this". It was not a loop. It was ONE fetch arriving as
twenty-five separate pictures, each one repainting the whole globe as it
decoded, three times over for the three stages of a focused fetch. These
are the rules that came out of that, pinned at the viewer layer, under node,
where a canvas op census is the only honest way to count repaints.

1. A BUNDLE ARRIVES ALL AT ONCE OR NOT AT ALL. A push stages, decodes, and
   commits in a single repaint. A reader never sees half of one bundle and
   half of another, and a bundle superseded by a newer one while it is still
   decoding never reaches the map at all.

2. AN IMAGE IS WHAT IT IS, NOT WHERE IT SAT. Sheets are keyed by content --
   bucket, ground, byte count -- so the previous tile's pixels can never be
   drawn inside the new tile's rectangle after a zoom. That was the other
   half of the stepping picture.

3. A SWITCH ALREADY WHERE YOU ARE PUTTING IT IS NOT A GESTURE. The panel
   re-pushes seven layer flags every twenty seconds; unchanged, they now
   cost nothing. What the short-circuited re-arm used to do for free -- an
   arriving bundle starting the loop -- the bundle does for itself.

4. TIME IS THE ONE THING AN ANIMATION ASSERTS. The tail of a long loop
   arrives in chunks and the chunks arrive out of order; the frame list is
   sorted by bucket every time it changes, deduped by bucket, and a running
   playhead stays on the FRAME it was on rather than the index it was on.

5. THE MESO TWIN IS NOT ALONG FOR THE RIDE. The same template serves the
   Mesoanalysis globe and every saved globe. A page that was never told how
   deep a loop to hold behaves exactly as it did: a fresh bundle replaces
   its frames, it does not merge them.

6. THE LOOP DOES NOT PLAY UNTIL IT IS FULLY LOADED. Evan again, in his own
   words -- "I want the loop on the globe to not play until it is fully
   loaded", and "a frame can't loop until it's clear". Every frame the dial
   asked for is on the page, every sheet of every frame has decoded, and
   every frame is rendered for the view being shown; until then the clock
   does not start, the map holds on the sharp live sky, the bar counts, and
   ▶ is dim. Then it starts by itself. Nobody clicks anything.

7. A LOOP STEP IS TWO BLITS. Evan again: "smoother, with more fps, like
   the flat loop player" -- and a shorter timer was never going to give
   him that. A step costs about 112 ms at world scale and 295 zoomed, of
   which the software raster of the vector ink is a steady ~55 ms of the
   SAME ink every step, so 48 frames at the old 120 ms dwell played at 4.2
   fps. So the disc of every frame and the ink over it are drawn once per
   camera into bitmaps of their own -- one frame per task, so the pane
   goes on answering while it happens -- and a step becomes two drawImage
   calls. The camera is the key to both: move it and every bitmap is
   thrown away rather than reused, because a cached disc served into the
   wrong projection is an hour-old sky at the wrong zoom that nobody can
   tell from a fresh one.

Rule 5 is why several of these run against a mesoanalysis page rather than
the imagery one, and why rule 6 has a test of its own whose whole job is to
prove that a page nobody spoke to still plays the moment it can. The layer
under test is the VIEWER; the builder and the panel have suites of their
own.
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

# Qt first, at module scope, for the reason test_satrad_globe gives: the
# platform has to be chosen before anything that might reach for a display
# imports. Nothing here makes a QApplication -- the page builders are pure
# Python and the page itself runs under node.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


# ---------------------------------------------------------------------------
# The two pages the template serves
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def satpage(tmp_path_factory):
    """The Satellite & Radar globe: chrome, no weather, everything live."""
    import fb_sat_globe
    return fb_sat_globe.emit(str(tmp_path_factory.mktemp("srlp")))


@pytest.fixture(scope="module")
def mesopage(tmp_path_factory):
    """The OTHER page built from this template -- one global wind tile, no
    storms. It is here because it is the thing most easily broken by work
    aimed at the imagery globe: it shares setLayer, FB_OVERLAY and ovDecode
    with the page above and knows nothing whatever about loops."""
    import fb_meso_web
    lon = np.arange(-180, 180, 4.0)
    lat = np.arange(-80, 80, 4.0)
    gx, gy = np.meshgrid(lon, lat)
    u = 20 + 30 * np.cos(np.radians(gy * 2))
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="Global",
                         source="fixture", step_deg=4.0)
    out = tmp_path_factory.mktemp("srlm")
    return fb_meso_web.emit(str(out), "ov", [t],
                            meta={"title": "Loop fixture",
                                  "source": "fixture", "valid": "06 Sep 12Z"})


# ---------------------------------------------------------------------------
# Bundles
# ---------------------------------------------------------------------------
# The imagery wire: opaque, so the animation bar rides it. THREE satellite
# sheets and TWO radar ones, because the whole point of the commit is what a
# multi-sheet bundle costs -- a one-sheet bundle cannot tell an atomic swap
# from the old cascade.
IMG_BUNDLE = {
    "built": "2026-09-06T12:10:00Z",
    "sat": {"label": "GeoColor imagery", "valid": "12:10 UTC",
            "source": "CIRA SLIDER", "mode": "imagery", "opaque": True,
            "birds": ["goes-19"],
            "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                        "valid": "12:10 UTC", "source": "world"},
                       {"img": "AAAB", "extent": [-100, -60, 20, 50],
                        "valid": "12:10 UTC", "source": "l1"},
                       {"img": "AAAC", "extent": [-90, -70, 30, 40],
                        "valid": "12:10 UTC", "source": "l2"}]},
    "radar": {"label": "Base reflectivity", "valid": "12:12 UTC",
              "source": "MRMS",
              "sheets": [{"img": "BBBB", "extent": [-180, 180, -85, 85],
                          "valid": "12:12 UTC", "source": "RainViewer"},
                         {"img": "BBBC", "extent": [-130, -60, 20, 55],
                          "valid": "12:12 UTC", "source": "MRMS CONUS"}]},
}

# The cloud-mode wire the mesoanalysis pane actually receives: a veil over an
# analysis rather than the product, so no `opaque` and no bar.
CLOUD_BUNDLE = {
    "built": "2026-09-06T12:10:00Z",
    "sat": {"label": "Cloud tops (IR window)", "valid": "12:10 UTC",
            "source": "SLIDER",
            "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                        "valid": "12:10 UTC", "source": "world"}]},
    "radar": {"label": "Base reflectivity", "valid": "12:12 UTC",
              "source": "MRMS",
              "sheets": [{"img": "BBBB", "extent": [-180, 180, -85, 85],
                          "valid": "12:12 UTC", "source": "RainViewer"},
                         {"img": "CCCC", "extent": [-105, -70, 25, 50],
                          "valid": "12:12 UTC", "source": "MRMS CONUS"}]},
}

NWS_ONLY = {
    "built": "2026-09-06T12:14:00Z",
    "nws": {"valid": "12:13 UTC", "extent": [-180, -60, 5, 75],
            "alerts": [], "watches": [], "mcds": [], "mpds": [],
            "outlooks": []},
}


def _frame(bucket, north):
    """One back frame, on a NORTH EDGE OF ITS OWN.

    A test with no pixels cannot read a picture, so every frame in these
    bundles covers a slightly different band of latitude and the frame on
    the map names itself through FB_OVERLAY_SHEETS. Ten-minute buckets on
    the wire, wall-clock stamps beside them, because the dedupe is supposed
    to trust the bucket and not the stamp."""
    stamp = bucket[8:10] + ":" + bucket[10:12] + " UTC"
    return {"bucket": bucket, "valid": stamp,
            "sheets": [{"img": "F" + bucket, "bucket": bucket,
                        "extent": [-180, 180, -north, north],
                        "valid": stamp, "source": "w"}]}


def _loop_bundle(base=None, frames=(("202609061140", 74),
                                    ("202609061150", 75))):
    b = json.loads(json.dumps(base if base is not None else IMG_BUNDLE))
    b["sat"]["frames"] = [_frame(bk, n) for bk, n in frames]
    return b


# WHAT LOOP THE PANEL IS ASKING FOR: the product it wears, how many buckets
# apart the frames sit, and the box the fine halves were built for. The page
# compares this against itself, never against anything it invents, so the
# tests below move one field of it at a time and watch what the loop does.
SIG = {"product": "geocolor", "stride": 1, "focus": None}


def _gate_bundle(frames=(), valid="12:10 UTC", bucket="202609061210"):
    """The imagery wire as a LOOP fetch delivers it: opaque, so the bar is
    up; one live world sheet; and however many back frames the builder
    managed to make this pass.

    ONE live sheet on purpose. Everything about the gate is a question of
    which picture has landed and which has not, so these bundles are built
    to be flushed a decode at a time -- one for the live sky, then one per
    frame, in that order. The atomic-commit tests above are where a
    multi-sheet bundle earns its keep; here it would only make the counting
    harder to read."""
    return {
        "built": "2026-09-06T12:10:00Z",
        "sat": {"label": "GeoColor imagery", "valid": valid,
                "bucket": bucket, "source": "CIRA SLIDER",
                "mode": "imagery", "opaque": True, "birds": ["goes-19"],
                "sheets": [{"img": "W" + bucket, "bucket": bucket,
                            "extent": [-180, 180, -85, 85],
                            "valid": valid, "source": "world"}],
                "frames": [_frame(bk, n) for bk, n in frames]},
    }


def _fine(bucket, north, focus):
    """A back frame built for a BOX -- what the fine half of a zoomed fetch
    ships. `focus` is what the page matches against the signature it was
    given, to a little over the half degree the panel rounds to."""
    f = _frame(bucket, north)
    f["focus"] = focus
    return f


# ---------------------------------------------------------------------------
# The harness
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _run(page, script, width=1280, height=800):
    """test_satrad_globe's `_run`, with one addition: the Image stub can be
    told to HOLD its onload.

    The stub there fires onload synchronously the moment `src` is set, which
    is what lets every existing test assert on the spot -- and which also
    means a staged bundle always commits before the next statement runs. A
    test about what happens WHILE a bundle is decoding needs the other
    behavior, so `defer(true)` queues the callbacks and `flush()` delivers
    them in the order the page asked for them. Synchronous is the default:
    it is the shape the rest of the suite was written against."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    /* EVERY RASTER ON THE PAGE, COUNTED. The projection writes its pixels
       through putImageData -- one call per disc, on an offscreen canvas
       the op census on 'cv' cannot see -- so this is the only way to ask
       whether a frame was DRAWN or merely blitted out of the cache. The
       recorder's prototype is patched, so it counts whichever canvas the
       call lands on. */
    var PUTS = 0;
    const _put = H.Ctx.prototype.putImageData;
    H.Ctx.prototype.putImageData = function () {
      PUTS++; return _put.apply(this, arguments);
    };
    function puts(reset) { var n = PUTS; if (reset) PUTS = 0; return n; }
    var PEND = [], DEFER = false, MADE = 0;
    global.Image = function () {
      var self = this;
      MADE++;
      this.onload = null; this.onerror = null;
      this.width = 1440; this.height = 680;
      Object.defineProperty(this, 'src', {set: function () {
        if (DEFER) PEND.push(self);
        else if (self.onload) self.onload();
      }});
    };
    function defer(on) { DEFER = !!on; }
    function made() { return MADE; }
    /* flush() delivers everything queued; flush(k) delivers the FIRST k,
       in the order the page asked for them (live sheets, then frame 0's,
       then frame 1's...). That order is what lets a test stand between two
       decodes and ask what the loop is doing there. */
    function flush(k) {
      var q = PEND.splice(0, k === undefined ? PEND.length : k);
      q.forEach(function (im) { if (im.onload) im.onload(); });
      return q.length;
    }
    /* Two clicks on the play button are exactly ONE step of the clock:
       the first pauses it, the second calls loopTick by hand. The harness
       queues timers rather than running them, and settle() drains every
       one in a loop -- two hundred laps of an animation -- so this is the
       only way to walk a running loop a frame at a time. */
    function step() {
      r.el('animplay').click();
      r.el('animplay').click();
      return north();
    }
    /* THE BUILD, RUN BY HAND. On the page the last decode schedules the
       one-frame-per-task build through setTimeout and the loop starts
       itself a few tasks later, with nobody clicking anything. Under this
       harness timers are queued rather than run, and settle() would drain
       two hundred steps of the CLOCK along with them -- so a test standing
       where the reader would be a moment later says so out loud. That is
       what FB_LOOP_BUILD is: the same tasks, synchronously, and the loop
       re-armed after them. */
    function build(n) { return r.window.FB_LOOP_BUILD(n); }
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const BUNDLE = %s;
    const CLOUD = %s;
    const NWSONLY = %s;
    const SIG = %s;
    function reset() { r.el('cv')._ctx.ops.length = 0; }
    function ops() { return r.ops('cv'); }
    /* HOW A REPAINT IS COUNTED. The field's own putImageData lands on the
       offscreen disc canvas, not on `cv`, so it is invisible to this
       census; setTransform is emitted exactly once per draw() at the top of
       the frame, on the canvas the reader is looking at. One draw, one
       setTransform -- measured, not assumed. */
    function paints() {
      return ops().filter(o => o.op === 'setTransform').length;
    }
    /* WHICH FRAME IS ON THE MAP, read off its north edge. The COARSEST
       sheet, deliberately: FB_OVERLAY_SHEETS lists finest first (the order
       ovAt consults them in), a back frame is one world sheet, and the live
       frame is a world sheet with finer tiles over it -- so the last entry
       is the one that means the same thing for both. */
    function north(k) {
      var s = r.window.FB_OVERLAY_SHEETS()[k || 'sat'];
      return s.length ? s[s.length - 1].extent[3] : null;
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           json.dumps(IMG_BUNDLE), json.dumps(CLOUD_BUNDLE),
           json.dumps(NWS_ONLY), json.dumps(SIG), script)
    res = subprocess.run([node, "-e", harness], capture_output=True,
                         text=True, timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


# ---------------------------------------------------------------------------
# Rule 1 -- the atomic commit
# ---------------------------------------------------------------------------
def test_a_bundle_commits_atomically(satpage):
    """Five pictures, ONE repaint. Before this the page installed the bundle
    first and repainted on every decode, so a five-sheet push was six frames
    of the globe and a real twenty-five-sheet one was twenty-five to forty,
    spread over several seconds -- the stepping Evan reported. Atomic is not
    an excuse to lose anything, either: all five sheets are on the map after
    the single repaint."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('radar', true);
      reset();
      r.window.FB_OVERLAY(BUNDLE);
      const out = {paints: paints(),
                   sat: r.window.FB_OVERLAY_SHEETS().sat.length,
                   radar: r.window.FB_OVERLAY_SHEETS().radar.length,
                   state: r.window.FB_OVERLAY_STATE()};
      console.log(JSON.stringify(out));
    """)
    assert got["paints"] == 1, \
        "a five-sheet bundle repainted %d times" % got["paints"]
    assert got["sat"] == 3 and got["radar"] == 2, \
        "the atomic commit lost sheets: %r" % got
    assert got["state"]["sat"] == "12:10 UTC"


def test_a_superseded_staging_bundle_is_abandoned(satpage):
    """A fetch takes a minute and the panel runs three stages per fetch, so
    a newer bundle routinely lands while an older one is still decoding. The
    older one must not reach the map at all -- not for a frame, not for the
    instant between its last decode and the newer one's. Held decodes make
    that visible: two bundles are pushed with every callback queued, both
    are then delivered, and what comes out the far side is ONE repaint
    wearing the SECOND bundle."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('radar', true);
      r.window.FB_OVERLAY(BUNDLE);              // a committed starting point
      const first = r.window.FB_OVERLAY_STATE().sat;
      defer(true);
      var stale = JSON.parse(JSON.stringify(BUNDLE));
      stale.sat.valid = '12:20 UTC';
      stale.sat.sheets.forEach(function (s) {
        s.valid = '12:20 UTC'; s.img = s.img + 'stale';
      });
      var fresh = JSON.parse(JSON.stringify(BUNDLE));
      fresh.sat.valid = '12:30 UTC';
      fresh.sat.sheets.forEach(function (s) {
        s.valid = '12:30 UTC'; s.img = s.img + 'fresh';
      });
      reset();
      r.window.FB_OVERLAY(stale);
      const staged = {paints: paints(),
                      sat: r.window.FB_OVERLAY_STATE().sat};
      r.window.FB_OVERLAY(fresh);
      const superseded = {paints: paints(),
                          sat: r.window.FB_OVERLAY_STATE().sat};
      flush();
      const done = {paints: paints(), sat: r.window.FB_OVERLAY_STATE().sat};
      console.log(JSON.stringify({first: first, staged: staged,
                                  superseded: superseded, done: done}));
    """)
    assert got["first"] == "12:10 UTC"
    assert got["staged"] == {"paints": 0, "sat": "12:10 UTC"}, \
        "a bundle reached the map before it had decoded"
    assert got["superseded"] == {"paints": 0, "sat": "12:10 UTC"}, \
        "the superseded bundle repainted on its way out"
    assert got["done"] == {"paints": 1, "sat": "12:30 UTC"}, \
        "the newer bundle did not land alone: %r" % got["done"]


def test_a_bundle_with_nothing_to_decode_commits_on_the_spot(satpage):
    """The warnings ride the same wire as the pictures and carry none of
    their own: an NWS-only bundle has no Image to wait for, and holding it
    until a three-second deadline would mean a tornado warning arriving
    three seconds after it was issued. Nothing to decode is a commit, at
    once, even with every decode in the building held."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      defer(true);                        // nothing may decode from here
      reset();
      r.window.FB_OVERLAY(NWSONLY);
      const out = {paints: paints(), state: r.window.FB_OVERLAY_STATE()};
      out.pending = flush();
      console.log(JSON.stringify(out));
    """)
    assert got["paints"] == 1, "the warnings-only bundle did not commit"
    assert got["state"]["nws"] == "12:13 UTC"
    assert got["state"]["sat"] == "off", \
        "a bundle that carries no satellite still claimed one"
    assert got["pending"] == 0, "an image-free bundle queued a decode"


def test_the_live_sky_becomes_a_back_frame_without_decoding_twice(satpage):
    """Rule 2, at the place it pays for itself. Ten minutes on, the world
    sheet the page is showing IS back frame N-1 of the next bundle, byte for
    byte -- the largest picture in the bundle, and under a positional key
    it was decoded again from scratch every refresh, on the main thread,
    forever. Keyed by what it is, the second bundle makes exactly ONE new
    Image: its own new sky."""
    old = {"img": "AAAA", "bucket": "202609061210", "valid": "12:10 UTC",
           "extent": [-180, 180, -85, 85], "source": "world"}
    new = dict(old, img="AAAB", bucket="202609061220", valid="12:20 UTC")
    first = {"built": "", "sat": {"label": "GeoColor imagery", "opaque": True,
                                  "valid": "12:10 UTC", "sheets": [old]}}
    second = {"built": "", "sat": {"label": "GeoColor imagery", "opaque": True,
                                   "valid": "12:20 UTC", "sheets": [new],
                                   "frames": [{"bucket": "202609061210",
                                               "valid": "12:10 UTC",
                                               "sheets": [old]}]}}
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      // the page decodes its own relief at boot; count from here
      const base = made();
      r.window.FB_OVERLAY(%s);
      const one = made() - base;
      r.window.FB_OVERLAY(%s);
      console.log(JSON.stringify({one: one, two: made() - base - one,
                                  n: r.el('animcount').textContent,
                                  glyph: r.el('animplay').textContent}));
    """ % (json.dumps(first), json.dumps(second)))
    assert got["one"] == 1, "the first sky did not decode"
    assert got["two"] == 1, \
        "the refresh re-decoded a picture it already held (%d new)" % got["two"]
    # the bar knows the back frame is there and parks on the live sky; the
    # loop switch is off, so nothing plays -- frames arriving is not consent
    assert got["n"] == "2/2" and got["glyph"] == "▶", got


def test_a_moved_tile_never_wears_the_old_tiles_pixels(satpage):
    """Rule 2, at the place it went wrong. A zoom ships the same NUMBER of
    sheets over different ground, and the old key -- layer plus position in
    the list -- said those were the same picture: until the new decode
    landed the page drew the previous tile's pixels inside the new tile's
    rectangle, which is what a sharp-edged patch of the wrong continent
    looks like. Here the tile moves from the western Atlantic to Europe with
    its bytes and its stamp untouched, which is precisely the case the old
    guard waved through. It must decode again, and the world sheet beside
    it -- genuinely unchanged -- must not."""
    world = {"img": "AAAA", "bucket": "202609061210", "valid": "12:10 UTC",
             "extent": [-180, 180, -85, 85], "source": "world"}
    here = {"img": "TTTT", "bucket": "202609061210", "valid": "12:10 UTC",
            "extent": [-100, -60, 20, 50], "source": "tile"}
    away = dict(here, extent=[-30, 10, 30, 60])
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);
      const base = made();
      r.window.FB_OVERLAY(%s);
      console.log(JSON.stringify({
          fresh: made() - base,
          ext: r.window.FB_OVERLAY_SHEETS().sat.map(s => s.extent)}));
    """ % (json.dumps({"built": "", "sat": {"label": "GeoColor imagery",
                                            "opaque": True,
                                            "valid": "12:10 UTC",
                                            "sheets": [world, here]}}),
           json.dumps({"built": "", "sat": {"label": "GeoColor imagery",
                                            "opaque": True,
                                            "valid": "12:10 UTC",
                                            "sheets": [world, away]}})))
    assert got["fresh"] == 1, \
        "the moved tile did not decode for its new ground (%d new images)" \
        % got["fresh"]
    assert got["ext"] == [[-30, 10, 30, 60], [-180, 180, -85, 85]], \
        "the tile is not being read at the ground it was built for: %r" % got


def test_the_committed_bundle_is_all_that_is_kept(satpage):
    """Content keys mean nothing overwrites anything, which is the whole
    point and also the bill: every world sheet and every tile the page has
    ever held stays addressable unless somebody lets go of it. A 24-frame
    loop refreshed on a five-minute rota is hundreds of megabytes of decoded
    pixels nobody can draw, so each commit drops whatever the committed
    bundle no longer points at. The proof is that going back costs a decode:
    push a bundle, push one that shares nothing with it, push the first
    again, and both of its pictures have to be read off the wire afresh."""
    first = {"built": "", "sat": {
        "label": "GeoColor imagery", "opaque": True, "valid": "12:10 UTC",
        "sheets": [{"img": "AAAA", "bucket": "202609061210",
                    "extent": [-180, 180, -85, 85]},
                   {"img": "TTTT", "bucket": "202609061210",
                    "extent": [-100, -60, 20, 50]}]}}
    second = {"built": "", "sat": {
        "label": "GeoColor imagery", "opaque": True, "valid": "12:20 UTC",
        "sheets": [{"img": "BBBB", "bucket": "202609061220",
                    "extent": [-180, 180, -85, 85]}]}}
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);
      r.window.FB_OVERLAY(%s);
      const base = made();
      r.window.FB_OVERLAY(%s);
      console.log(JSON.stringify({again: made() - base}));
    """ % (json.dumps(first), json.dumps(second), json.dumps(first)))
    assert got["again"] == 2, \
        "the commit kept %d of the two pictures nothing referenced" \
        % (2 - got["again"])


# ---------------------------------------------------------------------------
# Rule 3 -- the switch that changes nothing
# ---------------------------------------------------------------------------
def test_a_layer_pushed_where_it_already_is_costs_nothing(satpage):
    """The panel's twenty-second rota re-pushes all seven of its flags
    whether the reader touched anything or not, and every one of them used
    to buy a full frame of the globe -- a second and a half of the pane
    locking up, on a clock. Unchanged is now free; changed still repaints
    exactly once."""
    got = _run(satpage, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('sat', true);
      reset();
      r.window.FB_LAYER('sat', true);          // the same answer again
      const again = paints();
      // the rota, verbatim: every flag pushed SOFT at the value it holds
      ['sat', 'radar', 'wwa', 'spcww', 'disc', 'otlk', 'loop']
        .forEach(function (k) {
          r.window.FB_LAYER(k, !!r.window.FB_LAYER()[k], true);
        });
      const rota = paints();
      r.window.FB_LAYER('sat', false);         // a real change
      const changed = paints();
      console.log(JSON.stringify({again: again, rota: rota,
                                  changed: changed}));
    """)
    assert got["again"] == 0, "an unchanged switch repainted the globe"
    assert got["rota"] == 0, \
        "the 20-second layer rota still costs %d frames" % got["rota"]
    assert got["changed"] == 1, "a real switch stopped repainting"


def test_an_arriving_bundle_still_starts_the_loop_by_itself(satpage):
    """The half of the short-circuit above that could have gone wrong. The
    soft re-arm used to be what started a loop whose frames landed after the
    switch was already on; now that a no-op flag returns early, the BUNDLE
    has to arm the clock itself. It does -- and that is also what stops the
    rota restarting a loop the reader deliberately paused."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(BUNDLE);             // no frames on the wire yet
      r.window.FB_LAYER('loop', true);         // switched on with nothing to play
      const dry = r.el('animcount').textContent;
      r.window.FB_OVERLAY(%s);                 // frames land; no flag moves
      const wet = r.el('animcount').textContent;
      console.log(JSON.stringify({dry: dry, wet: wet, n: north()}));
    """ % json.dumps(_loop_bundle()))
    assert got["dry"] == "live", "a frameless bundle claimed a loop"
    assert got["wet"] == "1/3", \
        "the arriving frames did not arm the clock: %r" % got
    assert got["n"] == 74, "the loop did not open on the oldest frame"


# ---------------------------------------------------------------------------
# Rule 4 -- frames in time order
# ---------------------------------------------------------------------------
def test_the_tail_plays_in_time_order_however_it_arrives(satpage):
    """The observed bug, exactly: a 24-frame loop played 11:10, 11:20,
    11:30, 11:40, 10:30, 10:40 -- the chunks of the streamed tail prepended
    oldest-chunk-first in the order the panel happened to read them off
    disk. The list is sorted by bucket every time it changes, so the order
    the chunks arrive in stops mattering.

    And the playhead stays on its FRAME. Four older frames landing in front
    of a running loop used to jump it four steps back into the past; here
    two chunks of two land under a clock parked on 11:40 and it is still on
    11:40 afterwards."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);            // embedded: 11:40, 11:50
      r.window.FB_LAYER('loop', true);    // opens on 11:40 (north 74)
      const out = {start: north()};
      // the MIDDLE chunk first, then the oldest -- the scrambled order
      out.n1 = r.window.FB_FRAMES_MORE('sat', %s);
      out.mid = north();
      out.n2 = r.window.FB_FRAMES_MORE('sat', %s);
      out.old = north();
      // the same buckets again under different wall-clock stamps: a
      // dedupe that trusted the stamp would take all three
      out.n3 = r.window.FB_FRAMES_MORE('sat', %s);
      out.walk = {};
      for (var q = 0; q < 7; q++) {
        r.el('animfwd').click();
        out.walk[r.el('animcount').textContent] = north();
      }
      console.log(JSON.stringify(out));
    """ % (json.dumps(_loop_bundle()),
           json.dumps([_frame("202609061120", 72), _frame("202609061130", 73)]),
           json.dumps([_frame("202609061100", 70), _frame("202609061110", 71)]),
           json.dumps([dict(_frame("202609061120", 92), valid="11:21 UTC"),
                       dict(_frame("202609061100", 90), valid="11:01 UTC")])))
    assert got["start"] == 74, "the loop did not open on the oldest frame"
    assert got["n1"] == 4 and got["n2"] == 6, \
        "the streamed tail never joined the loop: %r" % got
    assert got["n3"] == 6, "a re-stamped bucket was taken twice"
    assert got["mid"] == 74 and got["old"] == 74, \
        "the playhead slid off its frame when the tail arrived"
    assert [got["walk"]["%d/7" % (i + 1)] for i in range(7)] == \
        [70, 71, 72, 73, 74, 75, 85], \
        "the loop does not play in time order: %r" % got["walk"]


# ---------------------------------------------------------------------------
# Rule 5 -- the mesoanalysis twin
# ---------------------------------------------------------------------------
def test_the_meso_globe_wears_a_pushed_bundle_exactly_as_before(mesopage):
    """The same template, a page that has never heard of a loop. A cloud-mode
    bundle installs, both radar sheets are readable at their own extents,
    the veil composites at the house 85% rather than as the product, and no
    animation bar appears. Everything above this line is allowed to be true
    only because this stays true."""
    got = _run(mesopage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('radar', true);
      reset();
      r.window.FB_OVERLAY(CLOUD);
      const out = {paints: paints(),
                   state: r.window.FB_OVERLAY_STATE(),
                   alpha: r.window.FB_OV_ALPHA('sat'),
                   sheets: r.window.FB_OVERLAY_SHEETS().radar.map(
                       s => s.extent),
                   bar: String(r.el('animbar').style.display || '')};
      console.log(JSON.stringify(out));
    """)
    assert got["state"] == {"sat": "12:10 UTC", "radar": "12:12 UTC",
                            "nws": "off", "sfc": "off"}
    assert got["alpha"] == 0.85, "the cloud veil went opaque"
    assert got["sheets"] == [[-105, -70, 25, 50], [-180, 180, -85, 85]], \
        "the mosaic is not being consulted before the world sheet"
    # never shown, so never given a display of its own -- the bar belongs to
    # a bundle that declares itself the product, and this one is a veil
    assert got["bar"] in ("", "none"), "a mesoanalysis page grew a scrubber"
    assert got["paints"] == 1


def test_a_page_never_told_about_a_loop_replaces_its_frames(mesopage):
    """The frame MERGE is the panel's ask, not the page's habit. A refresh
    on a page that was told how deep a loop to hold keeps what it already
    paid for; a page that was never told -- the mesoanalysis globe, every
    saved globe, every page built before this work -- goes on doing what it
    always did and takes the incoming list whole. Two frames in, then a
    refresh carrying one, and the loop is two steps long: the new frame and
    the live sky, with nothing kept from before."""
    got = _run(mesopage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);
      r.window.FB_LAYER('loop', true);
      const before = north();
      r.window.FB_OVERLAY(%s);
      // re-arm from a standing start so the clock reopens on the OLDEST
      // frame the page now holds -- which is the whole question
      r.window.FB_LAYER('loop', false);
      r.window.FB_LAYER('loop', true);
      const after = north();
      r.el('animfwd').click();
      const next = north();
      console.log(JSON.stringify({before: before, after: after,
                                  next: next}));
    """ % (json.dumps(_loop_bundle(CLOUD_BUNDLE)),
           json.dumps(_loop_bundle(CLOUD_BUNDLE,
                                   frames=(("202609061200", 66),)))))
    assert got["before"] == 74, "the loop did not open on the oldest frame"
    assert got["after"] == 66, \
        "a refresh merged frames on a page that never asked for a loop"
    assert got["next"] == 85, \
        "the two-step loop is not [the new frame, the live sky]: %r" % got


# ---------------------------------------------------------------------------
# Rule 6 -- the gate: "I want the loop on the globe to not play until it is
# fully loaded", and "a frame can't loop until it's clear"
# ---------------------------------------------------------------------------
def test_the_loop_holds_until_every_promised_frame_is_in(satpage):
    """The loop the reader asked for is five frames deep. Three of them
    arrive on the bundle and the rest stream in behind, and until the last
    one is on the page the clock does not start: the map goes on showing
    the SHARP live sky, the bar counts, and ▶ is dim.

    Before this the clock started the instant a second frame existed, so a
    twelve-frame ask played a two-frame flicker for the minute the other
    ten took to build -- and the reader, reasonably, read that as the loop
    being broken rather than as the loop being three seconds old."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(5, SIG);        // the dial's word, first
      reset();
      r.window.FB_OVERLAY(%s);                // 11:40, 11:50 + live = 3
      function look(extra) {
        var o = {state: r.window.FB_LOOP_STATE(),
                 count: r.el('animcount').textContent,
                 hint: r.el('animhint').textContent,
                 dim: !!r.el('animplay').disabled,
                 face: r.el('animplay').textContent,
                 north: north()};
        if (extra) for (var k in extra) o[k] = extra[k];
        return o;
      }
      const held = look({rack: /▶ Loop[^<]*/.exec(
                             r.el('lay').innerHTML)[0]});
      r.el('animplay').click();               // ▶ cannot help, and does not
      held.after_click = r.window.FB_LOOP_STATE().playing;
      r.window.FB_FRAMES_MORE('sat', %s);     // the fourth
      const four = look();
      r.window.FB_FRAMES_MORE('sat', %s);     // ...and the fifth
      const all = look();                     // here, decoded, none drawn
      build();                                // the tasks the pane runs
      const done = look();
      console.log(JSON.stringify({held: held, four: four, all: all,
                                  done: done}));
    """ % (json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                           ("202609061150", 75)))),
           json.dumps([_frame("202609061130", 73)]),
           json.dumps([_frame("202609061120", 72)])))
    assert got["held"]["state"]["playing"] is False, \
        "the loop started on three of the five frames it was promised"
    assert got["held"]["state"]["gate"] is True
    assert (got["held"]["state"]["want"], got["held"]["state"]["have"]) \
        == (5, 3)
    assert got["held"]["north"] == 85, \
        "the map is not holding on the live sky: %r" % got["held"]
    assert got["held"]["count"] == "3/5"
    assert got["held"]["hint"] == "Building the loop… 3/5", \
        "the bar does not say what it is waiting for: %r" % got["held"]
    assert got["held"]["dim"] is True, "▶ looked live while the gate was shut"
    assert got["held"]["rack"] == "▶ Loop · 3/5 frames", \
        "the rack row and the bar disagree: %r" % got["held"]["rack"]
    assert got["held"]["after_click"] is False, \
        "▶ started a loop that was not built yet"
    # the fourth frame is not the fifth, and four fifths is not a loop
    assert got["four"]["state"]["playing"] is False
    assert got["four"]["north"] == 85, "a partial loop reached the map"
    assert got["four"]["count"] == "4/5"
    # ...and neither is five frames nobody has drawn yet. The third of the
    # gate's conditions is the one Evan's second sentence is about -- "a
    # frame can't loop until it's clear" -- and it is the only one the page
    # can do something about by itself, so the bar names it and the build
    # gets on with it.
    assert got["all"]["state"]["playing"] is False, \
        "the loop started on frames that had never been projected: %r" % got
    assert (got["all"]["state"]["have"],
            got["all"]["state"]["rendered"]) == (5, 0)
    assert got["all"]["hint"] == "Rendering the loop… 0/5", \
        "the bar does not say what it is waiting for now: %r" % got["all"]
    # ...and the drawing starts it, with nobody clicking anything
    assert got["done"]["state"]["rendered"] == 5
    assert got["done"]["state"]["playing"] is True, \
        "the loop did not start itself when the frames were drawn: %r" % got
    assert got["done"]["state"]["idx"] == 0
    assert got["done"]["north"] == 72, "the loop did not open on the oldest"
    assert got["done"]["count"] == "1/5"
    assert got["done"]["hint"] == ""
    assert got["done"]["dim"] is False, "▶ stayed dim over a playing loop"


def test_the_loop_starts_itself_when_the_last_frame_decodes(satpage):
    """The other half of "fully loaded": a frame on the page is not a frame
    the reader can see. Every sheet has to have DECODED, or the first lap
    draws bare relief where the sky should be -- which is exactly what the
    old first lap did.

    Held decodes make the whole sequence visible. The bundle carries the
    loop entire; the live sky commits alone and the map wears it; the back
    frames land one at a time and repaint NOTHING, because none of them is
    on the map; and the last one starts the clock. Two repaints for the
    whole affair, against one per picture plus a flickering half-loop."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      defer(true);                            // nothing decodes unasked
      reset();
      r.window.FB_OVERLAY(%s);
      const staged = {paints: paints(), sat: r.window.FB_OVERLAY_STATE().sat};
      flush(1);                               // the live world sheet
      const live = {paints: paints(), state: r.window.FB_LOOP_STATE(),
                    hint: r.el('animhint').textContent, north: north()};
      flush(1); flush(1);                     // two of the three back frames
      const mid = {paints: paints(), state: r.window.FB_LOOP_STATE(),
                   north: north()};
      flush(1);                               // ...and the last one
      build();                                // ...and they are drawn
      const done = {paints: paints(), state: r.window.FB_LOOP_STATE(),
                    north: north(), hint: r.el('animhint').textContent};
      console.log(JSON.stringify({staged: staged, live: live, mid: mid,
                                  done: done}));
    """ % json.dumps(_gate_bundle(frames=(("202609061130", 73),
                                          ("202609061140", 74),
                                          ("202609061150", 75)))))
    assert got["staged"] == {"paints": 0, "sat": "off"}, \
        "the bundle reached the map before anything had decoded"
    assert got["live"]["paints"] == 1, "the live sky did not commit alone"
    assert got["live"]["state"]["playing"] is False, \
        "the clock started on frames that were still base64"
    assert (got["live"]["state"]["have"],
            got["live"]["state"]["decoded"]) == (4, 1)
    assert got["live"]["hint"] == "Rendering the loop… 0/4", \
        "the bar does not say it is still getting the frames ready: %r" % got
    assert got["live"]["north"] == 85
    assert got["mid"]["paints"] == 1, \
        "a back frame nobody can see repainted the globe %d time(s)" \
        % (got["mid"]["paints"] - 1)
    assert got["mid"]["state"]["playing"] is False
    assert got["mid"]["state"]["decoded"] == 3
    assert got["done"]["state"]["playing"] is True, \
        "the last decode did not start the loop: %r" % got["done"]
    assert got["done"]["paints"] == 2, \
        "the loop's first frame cost %d repaints" % (got["done"]["paints"] - 1)
    # ...and the build itself is none of them: it draws into canvases of
    # its own, which is the whole reason a twelve-frame loop can be made
    # ready under a page the reader is still looking at.
    assert got["done"]["north"] == 73, "the loop did not open on the oldest"
    assert got["done"]["hint"] == ""


def test_a_refresh_merges_by_bucket_and_does_not_stop_the_loop(satpage):
    """Five minutes on, the panel fetches again. The refresh used to
    replace the frame list wholesale -- a tail the panel had spent ten
    minutes streaming vanished and had to stream again, and a loop that was
    playing went back to frame nought.

    Merged by bucket instead: the new sky joins, the bucket both bundles
    carry is taken from the NEWER build (it may have earned finer tiles),
    the oldest is trimmed to the depth the dial asked for, and the clock is
    never touched."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);                // 11:40 11:50 12:00 + 12:10
      build();
      const start = {playing: r.window.FB_LOOP_STATE().playing,
                     north: north()};
      r.window.FB_OVERLAY(%s);                // the refresh: 12:00 12:10 + 12:20
      const after = {state: r.window.FB_LOOP_STATE(), north: north()};
      build();                                // ...drawn behind the clock
      const drawn = r.window.FB_LOOP_STATE();
      const walk = [step(), step(), step(), step()];
      console.log(JSON.stringify({start: start, after: after, drawn: drawn,
                                  walk: walk}));
    """ % (json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                           ("202609061150", 75),
                                           ("202609061200", 76)))),
           json.dumps(_gate_bundle(frames=(("202609061200", 86),
                                           ("202609061210", 87)),
                                   valid="12:20 UTC",
                                   bucket="202609061220"))))
    assert got["start"] == {"playing": True, "north": 74}
    assert got["after"]["state"]["playing"] is True, \
        "the five-minute refresh stopped the loop"
    assert got["after"]["state"]["have"] == 4, \
        "the merged loop is not four frames deep: %r" % got["after"]["state"]
    assert got["drawn"]["playing"] is True, \
        "drawing the merged frames disturbed the running clock: %r" % got
    assert got["drawn"]["rendered"] == 4, \
        "the frames the refresh brought were never drawn: %r" % got["drawn"]
    assert sorted(got["walk"]) == [75, 85, 86, 87], \
        "the merge did not keep the tail, take the newer build's 12:00 " \
        "and trim the oldest: %r" % got["walk"]


def test_a_deeper_dial_keeps_playing_and_a_shallower_one_trims(satpage):
    """The dial is a live control, not a reason to start over. Turned UP,
    the loop goes on playing at the depth it has while the new frames build
    -- stopping a good loop to wait for a better one is the very thing the
    gate exists to avoid -- and only the counts say it is still filling.
    Turned DOWN, the oldest frames are dropped and it plays on."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      build();
      const start = {playing: r.window.FB_LOOP_STATE().playing,
                     north: north()};
      const deep = {state: r.window.FB_LOOP_EXPECT(8, SIG),
                    rack: /▶ Loop[^<]*/.exec(r.el('lay').innerHTML)[0]};
      const thin = {state: r.window.FB_LOOP_EXPECT(2, SIG), north: north()};
      const walk = [step(), step()];
      console.log(JSON.stringify({start: start, deep: deep, thin: thin,
                                  walk: walk}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["start"] == {"playing": True, "north": 74}
    assert got["deep"]["state"]["playing"] is True, \
        "turning the dial up stopped a loop that was playing fine"
    assert (got["deep"]["state"]["want"],
            got["deep"]["state"]["have"]) == (8, 4)
    assert got["deep"]["rack"] == "▶ Loop · 4/8 frames", \
        "the rack row does not own up to a loop still filling: %r" % got
    assert got["thin"]["state"]["playing"] is True, \
        "turning the dial down stopped the loop"
    assert got["thin"]["state"]["have"] == 2, \
        "the loop was not trimmed to the two frames asked for: %r" % got
    assert got["thin"]["north"] == 76, \
        "the trim threw away the newest frames instead of the oldest"
    assert got["walk"] == [85, 76], \
        "a two-frame loop is [the newest back frame, the live sky]: %r" \
        % got["walk"]


def test_a_zoom_keeps_playing_and_sharpens_underneath(satpage):
    """A real zoom used to STOP the loop and count the sharpened frames in
    from one -- which at a forty-eight frame dial was a quarter of an hour
    of a still map after every zoom, and the reason Evan had never once
    seen the loop play. The world sheets are still a loop: it goes on
    playing them, the bar counts how many frames are sharp for the box in
    view, and a fine half that lands takes its frame's place IN PLACE --
    same bucket, same place in the lap, the playhead untouched.

    The match is still on the box the frame's fine half was built for, to a
    little over the half degree the panel rounds to: a fifth of a degree
    off is the same view and counts as sharp, a whole degree off does
    not."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      build();
      const wide = {playing: r.window.FB_LOOP_STATE().playing,
                    north: north()};
      // the reader zooms: same product, same stride, a box
      const zoomed = {state: r.window.FB_LOOP_EXPECT(4, %s),
                      hint: r.el('animhint').textContent,
                      dim: !!r.el('animplay').disabled};
      // the fine halves land: one a whole degree off the box, two on it
      r.window.FB_FRAMES_MORE('sat', %s);
      build();
      const part = {state: r.window.FB_LOOP_STATE(),
                    hint: r.el('animhint').textContent};
      r.window.FB_FRAMES_MORE('sat', %s);
      build();
      const sharp = {state: r.window.FB_LOOP_STATE(),
                     hint: r.el('animhint').textContent};
      const walk = [step(), step(), step(), step()];
      console.log(JSON.stringify({wide: wide, zoomed: zoomed, part: part,
                                  sharp: sharp, walk: walk}));
    """ % (json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                           ("202609061150", 75),
                                           ("202609061200", 76)))),
           json.dumps({"product": "geocolor", "stride": 1,
                       "focus": [30, 60, 10, 40]}),
           json.dumps([_fine("202609061140", 64, [31.2, 60, 10, 40]),
                       _fine("202609061150", 65, [30.4, 59.6, 10.2, 40.5])]),
           json.dumps([_fine("202609061200", 66, [30, 60, 10, 40])])))
    assert got["wide"] == {"playing": True, "north": 74}
    assert got["zoomed"]["state"]["playing"] is True, \
        "a zoom stopped a loop that was playing fine: %r" % got["zoomed"]
    assert got["zoomed"]["dim"] is False
    assert (got["zoomed"]["state"]["have"],
            got["zoomed"]["state"]["sharp"]) == (4, 1), \
        "only the live sky is sharp for a box nobody has built for: %r" % got
    assert got["zoomed"]["hint"] == \
        "Sharpening the loop for this view… 1/4", got["zoomed"]
    # the frame a degree off is NOT an upgrade and is not taken; the one a
    # fifth of a degree off is
    assert got["part"]["state"]["playing"] is True
    assert (got["part"]["state"]["have"],
            got["part"]["state"]["sharp"]) == (4, 2), \
        "a frame a degree off the box was counted as this view: %r" % got
    assert got["sharp"]["state"]["sharp"] == 3
    assert got["sharp"]["state"]["have"] == 4, \
        "an upgrade grew the loop instead of replacing the frame: %r" % got
    assert got["sharp"]["state"]["playing"] is True
    assert sorted(got["walk"]) == [65, 66, 74, 85], \
        "the lap is not [soft 11:40, sharp 11:50, sharp 12:00, live]: %r" \
        % got["walk"]


def test_a_deep_loop_starts_on_the_last_hour_and_deepens(satpage):
    """The dial says forty-eight and a bucket is twenty seconds of somebody
    else's server. Held until every one of them was in, the loop was a
    counter for a quarter of an hour; the reader closed the tab first,
    every time. Six frames is the last hour of sky and reads as motion, so
    that is where the clock starts -- never on the two-frame flicker the
    gate was built to stop -- and the older buckets join the running lap
    as they land, the bar saying how far along the ask is."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(48, SIG);
      r.window.FB_OVERLAY(%s);                // live alone
      r.window.FB_FRAMES_MORE('sat', %s);     // + 3 = four frames
      build();
      const four = {state: r.window.FB_LOOP_STATE(),
                    hint: r.el('animhint').textContent, north: north()};
      r.window.FB_FRAMES_MORE('sat', %s);     // + 2 = six
      build();
      const six = {state: r.window.FB_LOOP_STATE(),
                   hint: r.el('animhint').textContent,
                   dim: !!r.el('animplay').disabled};
      r.window.FB_FRAMES_MORE('sat', %s);     // an older one joins the lap
      build();
      const seven = {state: r.window.FB_LOOP_STATE(),
                     hint: r.el('animhint').textContent};
      console.log(JSON.stringify({four: four, six: six, seven: seven}));
    """ % (json.dumps(_gate_bundle(frames=(("202609061200", 76),))),
           json.dumps([_frame("202609061150", 75), _frame("202609061140", 74)]),
           json.dumps([_frame("202609061130", 73), _frame("202609061120", 72)]),
           json.dumps([_frame("202609061110", 71)])))
    assert got["four"]["state"]["playing"] is False, \
        "four frames of forty-eight started the clock: %r" % got["four"]
    assert got["four"]["north"] == 85, "a held loop left the live sky"
    assert got["four"]["hint"] == "Building the loop… 4/48"
    assert got["six"]["state"]["playing"] is True, \
        "the last hour of sky was in and drawn and nothing played: %r" \
        % got["six"]
    assert got["six"]["dim"] is False
    assert got["six"]["hint"] == "Loading older frames… 6/48"
    assert got["seven"]["state"]["playing"] is True
    assert (got["seven"]["state"]["have"],
            got["seven"]["state"]["rendered"]) == (7, 7), \
        "the frame that joined a running loop was never drawn ahead: %r" \
        % got["seven"]
    assert got["seven"]["hint"] == "Loading older frames… 7/48"


def test_the_echoes_are_matched_to_the_sky_by_bucket(satpage):
    """The radar's sources reach back three hours and a deep sky loop
    reaches back eight, and one layer used to be laid against the other by
    counting back from the end -- so every sky frame older than the oldest
    echo wore that oldest echo, and one bucket the radar feed skipped slid
    everything behind it ten minutes off its cloud. Matched by bucket
    instead: a sky frame plays with ITS minute's echoes, or with none."""
    bundle = _gate_bundle(frames=(("202609061130", 73),
                                  ("202609061140", 74),
                                  ("202609061150", 75),
                                  ("202609061200", 76)))
    rf = lambda bk, n: {"bucket": bk, "valid": bk[8:10] + ":" + bk[10:12],
                        "sheets": [{"img": "R" + bk, "bucket": bk,
                                    "extent": [-180, 180, -n, n],
                                    "valid": bk, "source": "rv"}]}
    bundle["radar"] = {"label": "Base reflectivity", "valid": "12:12 UTC",
                       "source": "RainViewer",
                       "sheets": [{"img": "Rlive", "valid": "12:12 UTC",
                                   "extent": [-180, 180, -50, 50],
                                   "source": "rv"}],
                       # 11:40 is MISSING, and nothing reaches 11:30
                       "frames": [rf("202609061150", 45),
                                  rf("202609061200", 46)]}
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('radar', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(5, SIG);
      r.window.FB_OVERLAY(%s);
      build();
      const first = [north(), north('radar')];
      const walk = [first];
      for (var q = 0; q < 4; q++) { step(); walk.push([north(), north('radar')]); }
      console.log(JSON.stringify({playing: r.window.FB_LOOP_STATE().playing,
                                  walk: walk}));
    """ % json.dumps(bundle))
    pairs = {sat: rad for sat, rad in got["walk"]}
    assert pairs == {73: None, 74: None, 75: 45, 76: 46, 85: 50}, \
        "a sky frame wore another minute's echoes: %r" % got["walk"]


def test_an_undecoded_frame_is_skipped(satpage):
    """The first lap used to draw whatever had not decoded yet as bare
    relief: a globe with the sky missing, once per undecoded bucket, which
    reads as a fault in the imagery rather than as a page that is still
    loading. The clock steps over a frame that has no picture and comes
    back for it when it lands.

    Run on a page that was never told to expect anything, deliberately.
    Skipping a blank is not part of the gate -- it is true of every loop
    this viewer has ever played, including the one on a globe saved to a
    file mid-animation."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);
      r.window.FB_LAYER('loop', true);        // ungated: plays at once
      const start = {want: r.window.FB_LOOP_STATE().want, north: north()};
      defer(true);                            // ...and this one never lands
      r.window.FB_FRAMES_MORE('sat', %s);     // 11:30, prepended
      const walk = [step(), step(), step(), step(), step()];
      flush();                                // 11:30's picture arrives
      const after = [step(), step(), step(), step()];
      console.log(JSON.stringify({start: start, walk: walk, after: after}));
    """ % (json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                           ("202609061150", 75),
                                           ("202609061200", 76)))),
           json.dumps([_frame("202609061130", 73)])))
    assert got["start"] == {"want": 0, "north": 74}
    assert 73 not in got["walk"], \
        "the loop drew a frame that had not decoded: %r" % got["walk"]
    assert got["walk"] == [75, 76, 85, 74, 75], \
        "the lap is not the frames that have pictures: %r" % got["walk"]
    assert 73 in got["after"], \
        "the skipped frame never came back once it decoded: %r" % got["after"]


def test_a_page_never_told_what_to_expect_plays_the_moment_it_can(satpage):
    """THE PIN. Everything above is allowed to be true only because this
    stays true.

    The gate is not a mode with a switch on it -- it is the presence of an
    ask. A page that has never heard FB_LOOP_EXPECT holds no gate, counts
    nothing, dims nothing, and starts playing the moment there are two
    frames to play, exactly as this viewer always has. The Mesoanalysis
    globe, every globe saved to a file and every page baked before this
    work fly this same template and none of them has a panel to speak the
    door.

    And FB_LOOP_RESET is the way back to it, for a page that WAS told."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_OVERLAY(%s);
      r.window.FB_LAYER('loop', true);
      const lit = {state: r.window.FB_LOOP_STATE(),
                   count: r.el('animcount').textContent,
                   hint: r.el('animhint').textContent,
                   dim: !!r.el('animplay').disabled,
                   face: r.el('animplay').textContent, north: north()};
      r.el('animplay').click();               // ▶ still pauses
      const paused = {playing: r.window.FB_LOOP_STATE().playing,
                      face: r.el('animplay').textContent};
      r.el('animplay').click();               // ...and still resumes
      const resumed = {playing: r.window.FB_LOOP_STATE().playing,
                       north: north()};
      // told, then untold
      r.window.FB_LOOP_EXPECT(6, SIG);
      const told = {playing: r.window.FB_LOOP_STATE().playing,
                    north: north(), dim: !!r.el('animplay').disabled};
      const back = {state: r.window.FB_LOOP_RESET(), north: north(),
                    dim: !!r.el('animplay').disabled};
      console.log(JSON.stringify({lit: lit, paused: paused,
                                  resumed: resumed, told: told, back: back}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75)))))
    assert got["lit"]["state"]["want"] == 0, "the page invented an ask"
    assert got["lit"]["state"]["gate"] is False, "an untold page grew a gate"
    assert got["lit"]["state"]["playing"] is True, \
        "an untold page held its loop: %r" % got["lit"]
    assert got["lit"]["north"] == 74, "the loop did not open on the oldest"
    assert got["lit"]["count"] == "1/3", \
        "the count is not the playhead's: %r" % got["lit"]["count"]
    assert got["lit"]["hint"] == ""
    assert got["lit"]["dim"] is False, "▶ was dimmed on an ungated page"
    assert got["paused"] == {"playing": False, "face": "▶"}
    assert got["resumed"] == {"playing": True, "north": 75}
    # told: three frames against six is not a loop, so it holds
    assert got["told"]["playing"] is False and got["told"]["north"] == 85
    assert got["told"]["dim"] is True
    # ...and untold again is untold, not "gated with a big number"
    assert got["back"]["state"]["want"] == 0
    assert got["back"]["state"]["playing"] is True, \
        "FB_LOOP_RESET left the page holding: %r" % got["back"]
    assert got["back"]["north"] == 74
    assert got["back"]["dim"] is False


def test_a_feed_that_cannot_fill_the_loop_plays_what_exists(satpage):
    """The dial asks for six frames of a sky that only has four. The
    builder makes what it can, the panel asks the feed twice and is told
    the same thing twice, and then it caps the ask -- and a capped loop
    PLAYS. Holding out for two buckets that were never scanned is not
    patience, it is a dead bar, and the reader is owed the sentence rather
    than a counter that never moves."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(6, SIG);
      r.window.FB_OVERLAY(%s);                 // only four frames exist
      const held = {state: r.window.FB_LOOP_STATE(),
                    hint: r.el('animhint').textContent};
      // the panel, having been told the feed has no more for this bucket
      const capped = {state: r.window.FB_LOOP_EXPECT(6, SIG, 4),
                      hint: r.el('animhint').textContent,
                      dim: !!r.el('animplay').disabled, north: north()};
      console.log(JSON.stringify({held: held, capped: capped}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["held"]["state"]["playing"] is False, \
        "the loop played four of the six frames it was promised"
    assert got["held"]["hint"] == "Building the loop… 4/6"
    assert got["capped"]["state"]["playing"] is True, \
        "a loop the feed cannot fill never played: %r" % got["capped"]
    assert got["capped"]["north"] == 74, "the capped loop did not open oldest"
    assert got["capped"]["hint"] == \
        "4 of 6 frames — the feed has no more", \
        "the bar does not own up to the short feed: %r" % got["capped"]
    assert got["capped"]["dim"] is False, "▶ stayed dim over a playing loop"


# ---------------------------------------------------------------------------
# Rule 7 -- the bitmaps, and the speed they buy
# ---------------------------------------------------------------------------
def test_fb_loop_speed_sets_the_dwell(satpage):
    """The rail's minus and plus, at the page's end of the wire.

    One number sets two things, which is the point of it: the dwell is
    1000/fps, and the hold on the newest frame is three dwells clamped to
    somewhere between two thirds of a second and a second and a half.
    Twenty frames a second gives a 50 ms step and the shortest hold the
    clamp allows; two gives a half-second step and the longest. There is
    deliberately no second control for the hold -- two dials for one
    rhythm is how you get a loop nobody can make look right.

    Out-of-range numbers are CLAMPED rather than refused. The rail clamps
    too, so a door that threw on a number the reader could not have typed
    would only ever fail somewhere else."""
    got = _run(satpage, """
      const out = {};
      [20, 2, 10, 0, 99, -4].forEach(function (f) {
        var st = r.window.FB_LOOP_SPEED(f);
        out[String(f)] = {fps: st.fps, dwell: st.dwell, hold: st.hold,
                          fpsEff: st.fpsEff};
      });
      out.junk = r.window.FB_LOOP_SPEED("wobble").fps;
      console.log(JSON.stringify(out));
    """)
    assert got["20"] == {"fps": 20, "dwell": 50, "hold": 700, "fpsEff": 20.0}
    assert got["2"] == {"fps": 2, "dwell": 500, "hold": 1400, "fpsEff": 2.0}
    assert got["10"] == {"fps": 10, "dwell": 100, "hold": 700, "fpsEff": 10.0}
    assert got["0"]["fps"] == 1, "the floor is one frame a second"
    assert got["0"]["hold"] == 1400
    assert got["99"]["fps"] == 30, "the ceiling is thirty"
    assert got["-4"]["fps"] == 1
    assert got["junk"] == 1, \
        "a door handed nonsense moved the speed anyway: %r" % got["junk"]


def test_a_drawn_step_is_a_blit_and_not_a_raster(satpage):
    """The whole of the smoothness fix, measured the only way it can be
    measured without a clock: by counting rasters.

    Every projected pixel on this page goes onto a canvas through
    putImageData -- one call per disc -- so a step that makes none of them
    drew nothing and blitted everything. Before this, each step
    inverse-projected the sphere again (112 ms at world scale) and
    re-rastered coastlines, borders and the graticule over it (another
    55), for a picture whose only difference from the last one was which
    sheet the sky came from.

    And the miss has to be real too, or the cache is just a way of showing
    stale pictures: a genuine zoom is a different camera, so the frames
    the reader is looking at now have to be drawn from scratch."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      const cold = build().rendered;
      puts(true);
      const walk = [step(), step(), step()];
      const hot = puts(true);
      /* a real zoom: every bitmap on the page was made for another
         camera and cannot be shown into this one */
      r.window.FB_AIM(-100, -60, 20, 50);
      const moved = r.window.FB_LOOP_STATE();
      puts(true);
      r.el('animfwd').click();               // one frame, drawn for real
      const after = puts(true);
      console.log(JSON.stringify({cold: cold, walk: walk, hot: hot,
                                  moved: moved, after: after}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["cold"] == 4, "the build did not draw the whole loop"
    assert got["walk"] == [75, 76, 85], \
        "the cached lap is not the loop: %r" % got["walk"]
    assert got["hot"] == 0, \
        "a step off the cache still rastered %d time(s)" % got["hot"]
    assert got["moved"]["cached"] == 0, \
        "the zoom kept discs drawn for the camera it left: %r" % got["moved"]
    assert got["moved"]["rendered"] == 0
    assert got["after"] >= 1, \
        "a frame at a camera nothing was drawn for was served out of the " \
        "cache anyway"


def test_a_polar_view_is_never_served_the_globes_disc(satpage):
    """N opens the north polar disc, and it is drawn by the SAME function
    the sphere is -- same code, same canvas, one branch on `mode` deciding
    whether the pixel is inverse-projected through a sphere or through a
    stereographic disc. Everything else about the camera can be identical:
    press N at world scale and the centre, the radius and the rim all stay
    exactly where they were.

    So `mode` has to be in the signature the bitmaps are kept under, and
    this is the test that says why: without it the polar frame is handed
    the equatorial disc, and a globe wearing a projection it was not drawn
    in is not a picture anybody can read.

    The discs are still HELD, note -- nothing was evicted. They are simply
    unreachable from a camera they were not drawn for, which is what a
    content-addressed cache is supposed to do."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      const round = build();
      r.fire('keydown', {key: 'n'});          // the north polar disc
      const polar = r.window.FB_LOOP_STATE();
      puts(true);
      r.el('animfwd').click();
      const drew = puts(true);
      console.log(JSON.stringify({round: round, polar: polar, drew: drew}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["round"]["rendered"] == 4
    assert got["polar"]["rendered"] == 0, \
        "the polar view counted the sphere's discs as its own: %r" % got
    assert got["polar"]["cached"] == 4, \
        "the discs were evicted rather than left unreachable: %r" % got
    assert got["drew"] >= 1, \
        "the polar disc was served a frame projected for the sphere"


def test_any_draw_that_is_not_a_step_throws_the_ink_away(satpage):
    """How the ink stays honest, and it is by construction rather than by
    signature. The alternative was a list of every flag the line work
    reads -- twenty-odd of them, needing to be right forever -- and the
    first one anybody forgot would be a coastline drawn for the layer
    state before last, on a page whose whole job is to be trusted.

    So: any draw that is not a loop step drops the ink, and the next step
    pays one ~60 ms rebuild for it. A layer switched is such a draw. The
    FRAMES survive it, though -- what the roads switch changes is drawn
    over the disc, not into it -- which is the difference between throwing
    away 5 MB and throwing away half a gigabyte."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      const built = build();
      r.window.FB_LAYER('roads', true);       // a draw, and not a step
      const after = r.window.FB_LOOP_STATE();
      step();
      const back = r.window.FB_LOOP_STATE();
      console.log(JSON.stringify({built: built, after: after, back: back}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["built"]["ink"] is True, "the build never drew the ink"
    assert got["after"]["ink"] is False, \
        "a layer switch left the loop blitting the ink it drew before it"
    assert got["after"]["cached"] == 4, \
        "a layer switch threw away the frames as well: %r" % got["after"]
    assert got["back"]["ink"] is True, \
        "the step after did not draw the ink again: %r" % got["back"]


def test_the_build_door_draws_one_frame_per_task(satpage):
    """FB_LOOP_BUILD, which is the same work the page does through a
    timer, done synchronously and countable.

    One task is one frame -- that is what keeps the pane answering while a
    twelve-frame loop is made ready, and it is worth pinning because the
    obvious implementation (one pass, all of them) is four seconds of a
    frozen pane at a sector zoom. The last task is the ink.

    Asked for the lot, it stops when there is nothing left rather than
    spinning: the door is also how the print path and this suite avoid
    driving a build that never ends."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      const one = build(1);
      const two = build(1);
      const rest = build();
      const again = build();
      console.log(JSON.stringify({one: one, two: two, rest: rest,
                                  again: again}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["one"]["rendered"] == 1, \
        "one task drew %d frames" % got["one"]["rendered"]
    assert got["one"]["playing"] is False, "one frame is not a loop"
    assert got["two"]["rendered"] == 2
    assert got["rest"]["rendered"] == 4, \
        "the door left the loop unfinished: %r" % got["rest"]
    assert got["rest"]["ink"] is True
    assert got["rest"]["playing"] is True, \
        "the last task did not open the gate: %r" % got["rest"]
    assert got["again"]["rendered"] == 4, \
        "a second call redrew a loop that was already drawn"


def test_a_spin_stands_the_clock_down_and_the_settle_starts_it_again(satpage):
    """A drag mid-loop. The reader has taken hold of the planet, and what
    they want back is the planet turning -- not an hour of sky flicking
    past under their hand while they aim it. So the clock stands down for
    the length of the gesture and the frame in hand follows the drag
    through the ordinary path, at drag quality, like any other spin.

    The settle is where it comes back: the camera has landed, the loop is
    redrawn for wherever that is, and the clock starts again on the frame
    it stopped on."""
    got = _run(satpage, """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      build();
      const play = r.window.FB_LOOP_STATE();
      r.el('cv').dispatch('mousedown',
                          {clientX: 400, clientY: 300, button: 0});
      const down = r.window.FB_LOOP_STATE();
      r.fire('mouseup', {});
      const up = r.window.FB_LOOP_STATE();
      console.log(JSON.stringify({play: play, down: down, up: up}));
    """ % json.dumps(_gate_bundle(frames=(("202609061140", 74),
                                          ("202609061150", 75),
                                          ("202609061200", 76)))))
    assert got["play"]["playing"] is True
    assert got["down"]["playing"] is False, \
        "the loop went on stepping while the reader was spinning the globe"
    assert got["down"]["idx"] == got["play"]["idx"], \
        "the drag moved the playhead: %r" % got["down"]
    assert got["up"]["playing"] is True, \
        "the clock never came back after the spin: %r" % got["up"]


def test_a_bundle_that_names_its_buckets_drops_the_frames_outside_them(
        satpage):
    """ONE CLOCK PER LOOP. The builder steps on the clock of the birds in
    view -- thirty minutes once Meteosat-9's share is on screen -- and
    steps past a bucket a painting bird has no scan of its own in, and it
    says which buckets the loop is (`sat.loop.buckets`). The page used to
    keep every frame it held that the new bundle did not replace, so a
    view turned from America to the Indian Ocean played a thirty-minute
    loop with ten-minute frames still threaded through it. A bundle that
    names no list merges exactly as before."""
    ten = _gate_bundle(frames=(("202609061130", 73), ("202609061140", 74),
                               ("202609061150", 75)))
    thirty = _gate_bundle(frames=(("202609061100", 70),
                                  ("202609061130", 73)))
    thirty["sat"]["loop"] = {"buckets": ["202609061100", "202609061130"],
                             "clock": 30}
    unnamed = _gate_bundle(frames=(("202609061100", 70),
                                   ("202609061130", 73)))
    script = """
      r.window.FB_LAYER('sat', true);
      r.window.FB_LAYER('loop', true);
      r.window.FB_LOOP_EXPECT(4, SIG);
      r.window.FB_OVERLAY(%s);
      const before = r.window.FB_LOOP_STATE().have;
      r.window.FB_OVERLAY(%s);
      r.window.FB_LOOP_EXPECT(r.window.FB_LOOP_STATE().have, SIG);
      build();
      const seen = {};
      for (var k = 0; k < 8; k++) seen[step()] = 1;
      console.log(JSON.stringify({before: before,
                                  after: r.window.FB_LOOP_STATE().have,
                                  seen: Object.keys(seen).map(Number)
                                        .sort(function (a, b) {
                                          return a - b; })}));
    """
    got = _run(satpage, script % (json.dumps(ten), json.dumps(thirty)))
    assert got["before"] == 4
    assert got["seen"] == [70, 73, 85], \
        "a frame outside the named loop kept playing: %r" % got
    assert got["after"] == 3
    old = _run(satpage, script % (json.dumps(ten), json.dumps(unnamed)))
    assert 74 in old["seen"] and 75 in old["seen"], \
        "a bundle naming no buckets stopped merging: %r" % old
