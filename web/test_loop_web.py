"""The Preview loop as a file you can send someone.

WHAT THIS PINS.

1. Size. A 13-frame radar loop is 9-35 MB of source PNG and base64 adds a
   third on top; embedded verbatim that is a page no browser opens happily.
   Frames are scaled and re-encoded to a budget, lossless first because these
   are maps — JPEG's ringing lands hardest on exactly the thin bright lines
   (coastlines, county borders, contour labels) a forecaster is reading.

2. Frame identity. A loop labeled "frame 7 of 13" is a worse product than one
   labeled by valid time, and the stamp is already sitting in the filename.

3. The controls that make a loop READ rather than watched: rock (reverse at
   the ends rather than snapping back), and the A/B blink, which is how you
   see what moved between two times.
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
import json
import os
import re
import shutil
import subprocess

import pytest

import fb_loop_web


def _frames(tmp_path, n=6, w=400, h=300, noise=False):
    """n synthetic product frames, named the way real ones are."""
    from PIL import Image, ImageDraw
    out = []
    for i in range(n):
        im = Image.new("RGB", (w, h), (32, 38, 47))
        d = ImageDraw.Draw(im)
        # A moving feature, so a blink test has something that actually moves.
        d.ellipse([20 + i * 40, 100, 90 + i * 40, 170], fill=(0, 191, 255))
        if noise:
            # Photographic-ish content: defeats palette quantization, which is
            # what forces the JPEG fallback on a satellite underlay.
            import random
            rnd = random.Random(i)
            px = im.load()
            for y in range(h):
                for x in range(w):
                    px[x, y] = (rnd.randrange(256), rnd.randrange(256),
                                rnd.randrange(256))
        p = tmp_path / f"okinawa_2026081{i}_1355{i:02d}_{i:03d}.png"
        im.save(p)
        out.append(str(p))
    return out


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------
def test_frames_are_scaled_down_to_the_width_budget(tmp_path):
    """A 1680 px radar frame is far more than a browser pane shows."""
    paths = _frames(tmp_path, n=3, w=1680, h=1286)
    out = fb_loop_web.emit(str(tmp_path / "loop.html"), paths, max_width=800)
    assert out["width"] == 800 and out["scaled"] is True


def test_a_small_frame_is_not_upscaled(tmp_path):
    """Scaling is a budget, not a target."""
    paths = _frames(tmp_path, n=3, w=400, h=300)
    out = fb_loop_web.emit(str(tmp_path / "loop.html"), paths, max_width=1600)
    assert out["width"] == 400 and out["scaled"] is False


def test_maps_stay_lossless_when_they_fit(tmp_path):
    """Flat-color product frames must not be handed to JPEG just because it is
    smaller — the ringing lands on the county lines."""
    paths = _frames(tmp_path, n=4)
    out = fb_loop_web.emit(str(tmp_path / "loop.html"), paths)
    assert out["format"] == "PNG"


def test_a_frame_set_that_cannot_fit_falls_back_to_jpeg(tmp_path):
    """...but a photographic underlay will never fit losslessly, and shipping
    a 60 MB page is worse than shipping a compressed one."""
    paths = _frames(tmp_path, n=4, w=600, h=450, noise=True)
    out = fb_loop_web.emit(str(tmp_path / "loop.html"), paths,
                           budget=200 * 1024)          # a budget PNG can't meet
    assert out["format"] == "JPEG"
    assert out["bytes"] > 0


def test_a_loop_needs_more_than_one_frame(tmp_path):
    paths = _frames(tmp_path, n=1)
    with pytest.raises(ValueError, match="two frames"):
        fb_loop_web.emit(str(tmp_path / "loop.html"), paths)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("name,want", [
    ("okinawa_20260806_135548_006.png", "08/06 13:55Z"),
    ("sat_conus_geocolor_20260815_071500_000.png", "08/15 07:15Z"),
    ("no_stamp_here.png", None),
])
def test_a_filename_stamp_is_read_when_there_is_one(name, want):
    assert fb_loop_web.frame_label(name) == want


def test_a_run_stamp_shared_by_every_frame_is_not_used_as_a_valid_time():
    """THE BUG THIS PINS. Real product frames carry the RUN time, not the
    frame's valid time: okinawa_20260806_135548_000 .. _012 all say 13:55:48
    and only the index moves. Labeling each frame with that stamp asserts that
    thirteen different radar scans are the same moment — worse than no label.

    The first version of this shipped exactly that, and the test fixture hid it
    by varying the date per frame, which no real product does."""
    same_run = [f"okinawa_20260806_135548_{i:03d}.png" for i in range(13)]
    got = fb_loop_web.frame_labels(same_run)
    assert len(set(got)) == 13, "frames are not distinguishable"
    assert got[0] == "Frame 1 of 13"
    assert "13:55" not in " ".join(got)


def test_genuinely_per_frame_stamps_are_still_used():
    """...but when the stamps DO vary they are the better label, and the
    fallback must not throw that away."""
    varied = [f"sat_conus_2026081{i}_07{i}500_{i:03d}.png" for i in range(1, 5)]
    got = fb_loop_web.frame_labels(varied)
    assert got[0].endswith("Z") and "Frame" not in got[0]
    assert len(set(got)) == 4


# ---------------------------------------------------------------------------
# The page
# ---------------------------------------------------------------------------
def _run(page, body, tmp_path):
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    html = open(page, encoding="utf-8").read()
    scripts = re.findall(r"<script(?![^>]*type=\"application/json\")[^>]*>(.*?)</script>",
                         html, re.S)
    blob = re.search(r'<script id="fb-loop" type="application/json">(.*?)</script>',
                     html, re.S).group(1)
    harness = """
const els = {};
let timers = [];
function elStub(id, tag) {
  const e = {id, tag, style:{}, dataset:{}, children:[], _cls:new Set(),
    classList:{add:(c)=>e._cls.add(c), remove:(c)=>e._cls.delete(c),
      toggle:(c,f)=>{ if(f===undefined) e._cls.has(c)?e._cls.delete(c):e._cls.add(c);
                      else f?e._cls.add(c):e._cls.delete(c); },
      contains:(c)=>e._cls.has(c)},
    appendChild(c){ this.children.push(c); return c; },
    addEventListener(k,f){ (this._h=this._h||{})[k]=f; },
    fire(k, ev){ if(this._h && this._h[k]) this._h[k].call(this, ev||{}); },
    getContext:()=>({}), querySelector:()=>null,
    get className(){ return [...e._cls].join(' '); },
    set className(v){ e._cls = new Set(String(v).split(/\\s+/).filter(Boolean)); }};
  Object.defineProperty(e, 'textContent',
    {get(){return e._t||'';}, set(v){e._t=v;}, configurable:true});
  Object.defineProperty(e, 'innerHTML',
    {get(){return e._i||'';}, set(v){e._i=v;}, configurable:true});
  return e;
}
const byAttr = {};
global.document = {
  getElementById:(id)=> (els[id] = els[id] || elStub(id)),
  createElement:(t)=> elStub('new-'+t, t),
  querySelectorAll:(sel)=>{
    const m = /\\[data-(\\w+)\\]/.exec(sel); if(!m) return [];
    return byAttr[m[1]] || [];
  },
  querySelector:()=>null, addEventListener(){},
  body: elStub('body'), head: elStub('head'),
  documentElement:{clientWidth:1200, clientHeight:800}
};
global.window = global;
global.addEventListener = (k,f)=>{ (global._h=global._h||{})[k]=f; };
global.setInterval = (f,ms)=>{ timers.push({f,ms}); return timers.length; };
global.clearInterval = (i)=>{};
global.performance = {now:()=>0};
global.requestAnimationFrame = ()=>0;
global.devicePixelRatio = 1;
global.ResizeObserver = class { observe(){} disconnect(){} };
// The toolbar buttons the page looks up by data-attribute.
['loop','rock','once'].forEach(m=>{ const e=elStub('mode-'+m); e.dataset.mode=m;
  (byAttr.mode=byAttr.mode||[]).push(e); });
[-1,1].forEach(v=>{ const e=elStub('fps'+v); e.dataset.fps=String(v);
  (byAttr.fps=byAttr.fps||[]).push(e); });
global.__els = els; global.__timers = timers; global.__byAttr = byAttr;
// The baked payload, which FB.payload() reads off the script element.
els['fb-loop'] = elStub('fb-loop');
els['fb-loop'].textContent = process.env.FB_LOOP_BLOB;
"""
    src = harness + "\n" + "\n".join(scripts) + "\n" + body
    f = tmp_path / "run.js"
    f.write_text(src, encoding="utf-8")
    env = dict(os.environ, FB_LOOP_BLOB=blob)
    r = subprocess.run([node, str(f)], capture_output=True, text=True,
                       timeout=60, env=env)
    assert r.returncode == 0, r.stderr[:2000]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    d = tmp_path_factory.mktemp("loop")
    from PIL import Image, ImageDraw
    paths = []
    for i in range(5):
        im = Image.new("RGB", (200, 150), (32, 38, 47))
        ImageDraw.Draw(im).ellipse([10 + i * 30, 50, 60 + i * 30, 100],
                                   fill=(0, 191, 255))
        p = d / f"okinawa_2026081{i}_1355{i:02d}_{i:03d}.png"
        im.save(p)
        paths.append(str(p))
    out = fb_loop_web.emit(str(d / "loop.html"), paths,
                           meta={"title": "Radar — Okinawa"}, fps=8)
    return out["path"]


def test_every_frame_is_stacked_not_swapped(page, tmp_path):
    """A browser decodes an image on first paint, so swapping one <img>'s src
    stutters through the whole first cycle. Stacking pre-decodes them."""
    got = _run(page, """
      console.log(JSON.stringify({
        imgs: __els.stage.children.length,
        onAtStart: __els.stage.children.filter(c => c.classList.contains('on')).length
      }));
    """, tmp_path)
    assert got["imgs"] == 5
    assert got["onAtStart"] == 1, "more than one frame visible at once"


def test_the_frame_stamp_follows_the_frame(page, tmp_path):
    """The valid time on screen has to be the valid time of what is shown."""
    got = _run(page, """
      const scrub = __els.scrub;
      scrub.value = 3; scrub.fire('input');
      console.log(JSON.stringify({stamp: __els.stamp.textContent,
                                  count: __els.count.textContent}));
    """, tmp_path)
    assert got["stamp"] == "08/13 13:55Z"
    assert got["count"] == "4 / 5"


def test_rock_reverses_at_the_end_instead_of_snapping_back(page, tmp_path):
    """On a radar loop, snapping back reads as the storm teleporting."""
    got = _run(page, """
      const tick = __timers[0].f;
      __els['mode-rock'] ? 0 : 0;
      __byAttr.mode.find(e => e.dataset.mode === 'rock').fire('click');
      const seen = [];
      for (let i = 0; i < 8; i++) { tick(); seen.push(+__els.scrub.value); }
      console.log(JSON.stringify({seen}));
    """, tmp_path)
    # 5 frames: forward to the end, then back down rather than to 0.
    assert got["seen"] == [1, 2, 3, 4, 3, 2, 1, 0], got["seen"]


def test_loop_wraps_to_the_start(page, tmp_path):
    got = _run(page, """
      const tick = __timers[0].f;
      const seen = [];
      for (let i = 0; i < 6; i++) { tick(); seen.push(+__els.scrub.value); }
      console.log(JSON.stringify({seen}));
    """, tmp_path)
    assert got["seen"] == [1, 2, 3, 4, 0, 1], got["seen"]


def test_ab_blink_needs_two_marks_and_then_alternates(page, tmp_path):
    """The blink is the reason this beats an MP4 — but it must refuse to start
    half-configured rather than blinking against a frame nobody chose."""
    got = _run(page, """
      const out = {};
      __els['btn-ab'].fire('click');
      out.refused = __els.status.textContent;

      __els.scrub.value = 1; __els.scrub.fire('input');
      __els['set-a'].fire('click');
      __els.scrub.value = 4; __els.scrub.fire('input');
      __els['set-b'].fire('click');
      out.lab = __els['ab-lab'].textContent;

      __els['btn-ab'].fire('click');
      const tick = __timers[__timers.length - 1].f;
      const seen = [+__els.scrub.value];
      for (let i = 0; i < 4; i++) { tick(); seen.push(+__els.scrub.value); }
      out.seen = seen;
      out.rate = __timers[__timers.length - 1].ms;
      console.log(JSON.stringify(out));
    """, tmp_path)
    assert "Mark two frames" in got["refused"]
    assert got["lab"] == "A 2 · B 5"
    assert got["seen"] == [1, 4, 1, 4, 1], got["seen"]
    assert got["rate"] > 200, "blinking at the loop's fps is a strobe, not a comparison"


_LIVE_TIMERS = """
  // The harness's clearInterval forgets nothing; count the live timers here.
  const live = new Set();
  global.setInterval = (f, ms) => { const id = __timers.push({f, ms}); live.add(id); return id; };
  global.clearInterval = (id) => { live.delete(id); };
"""


def test_blink_off_while_paused_stays_paused(page, tmp_path):
    """Blink on, pause to study a frame, blink off: the loop used to start
    moving again under a button still reading "▶ Play"."""
    got = _run(page, _LIVE_TIMERS + """
      __els['btn-play'].fire('click');                 // pause the startup loop
      __els.scrub.value = 1; __els.scrub.fire('input');
      __els['set-a'].fire('click');
      __els.scrub.value = 3; __els.scrub.fire('input');
      __els['set-b'].fire('click');
      const key = (k) => global._h.keydown({key: k, preventDefault() {}});
      key('k');                                        // blink on: plays
      const blinkingLive = live.size;
      key(' ');                                        // pause on a frame
      const frame = +__els.scrub.value;
      key('k');                                        // blink off
      console.log(JSON.stringify({
        blinkingLive, live: live.size, frame, after: +__els.scrub.value,
        btn: __els['btn-play'].textContent}));
    """, tmp_path)
    assert got["blinkingLive"] == 1
    assert got["btn"] == "▶ Play"
    assert got["live"] == 0, "a timer is running under a paused button"
    assert got["after"] == got["frame"]


def test_blink_on_while_playing_blinks_at_the_blink_rate(page, tmp_path):
    """play() returns early when already playing, so turning blink on during
    playback kept the loop's own fps -- a strobe, not a comparison."""
    got = _run(page, _LIVE_TIMERS + """
      const key = (k) => global._h.keydown({key: k, preventDefault() {}});
      key('a');                                        // A = the first frame, still playing
      __timers[0].f();                                 // the loop moves on
      key('b');                                        // B = the second
      key('k');
      const last = __timers[__timers.length - 1];
      console.log(JSON.stringify({live: live.size, ms: last.ms,
                                  btn: __els['btn-play'].textContent}));
    """, tmp_path)
    assert got["btn"].endswith("Pause")
    assert got["live"] == 1
    assert got["ms"] > 200, got
