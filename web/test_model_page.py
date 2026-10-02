"""The Products model page — College of DuPage's forecast page, as ONE web page.

WHAT THIS PINS. gui_web/model_page.html is the whole page now: the sidebar
(Select Model, Select Run, the products as accordions, the 8-column hour
grid), the picture, the timer bar with its hour handle, the five buttons,
the loop engine and the keyboard, all in the browser. Qt hands it the state
(window.FB_SET) and drains its picks (window.FB_TAKE_EVENTS); the page owns
nothing but the view. Evan, 2026-09-16, on how NexLab's page is built: "i'd
like to make the products tab under mesoanalysis to mimic this".

The rules, most of them COD's own (ani-desk.js / behavior-desk.js):

  * a lit cell is a BUILT hour and the only kind you can land on; a cell the
    model does not post is marked, not merely dim;
  * the loop is forward-only at a rate off the ladder, dwells on the last
    frame, and wraps; STEPPING stops it and wraps; a grid click stops it;
  * the state push is a MERGE: a landed piece of the fan you are looping
    lights squares and nothing else — a different product keeps the hour
    when it has it and resumes a loop that was running;
  * every pick is an event for Qt, never a change of the page's own mind —
    and a loop does not narrate every tick, only where it stopped;
  * frames are decoded in a WINDOW around the hour on screen, never all at
    once — ours are 3600x2304, not COD's 800x600 — and a frame that is still
    a PNG (no proxy yet) is decoded only four deep, wherever it sits.

Driven under node with gui_web/fb_headless.js plus an Image stub whose loads
are deferred, so a test can stand between "asked for" and "decoded". Draws
are coalesced onto requestAnimationFrame, so a test that counts them settles
first.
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

import fb_model_web

HEADLESS = os.path.join(_fb_sources.ROOT,
                        "gui_web", "fb_headless.js")


def _state(**over):
    """A realistic state: a nine-hour CONUS fan, four hours built, one the
    model does not post."""
    s = {
        "key": "fan:forecast_maps.py mslp --model gfs", "mode": "Forecast",
        "regions": [{"label": "United States", "code": "CONUS"},
                    {"label": "Europe", "code": "EU"}],
        "region": "United States",
        "sectors": [{"label": "CONUS", "key": ""}, {"label": "NW", "key": "nw"}],
        "sector": "CONUS", "sector_label": "Sector",
        "models": [{"group": "Short Range", "name": "HRRR", "note": "F048", "tip": "h"},
                   {"group": "Long Range", "name": "GFS", "note": "F384", "tip": "g"}],
        "model": "GFS", "model_enabled": True,
        "runs": {"items": ["Latest", "12Z Wed 16 Sep"], "current": "Latest",
                 "enabled": True, "tip": "posted cycle", "loading": False},
        "catalog": [{"group": "Surface", "items": ["Surface Forecast (MSLP)", "2 m Temperature"]},
                    {"group": "Upper Air", "items": ["500 mb Relative Vorticity"]}],
        "group": "Surface", "product": "Surface Forecast (MSLP)",
        "hours": list(range(0, 49, 6)),
        "built": {str(h): f"file:///fan/frame_{h:03d}.web.jpg" for h in (0, 6, 12, 18)},
        "skip": [48],
        "step": "6", "steps": ["1", "3", "6", "12", "24"], "window": [0, 48],
        "max_hour": 384,
        "geo": {"axes_px": [100, 50, 3500, 2250], "extent": [-130.0, -60.0, 20.0, 55.0],
                "native": [3600, 2304]},
        "run_stamp": "", "building": "",
        "rota": "idle", "rota_hint": "", "why": "",
        "fan_enabled": True, "fronts": {"on": False, "enabled": True},
        "output": {"mode": "fan", "fhr": "0"},
        "empty": "nothing built",
    }
    s.update(over)
    return s


HARNESS = r"""
const H = require(%(headless)s); const fs = require('fs');
// An Image whose load is DEFERRED until flush(): the page has to cope with
// frames that were asked for and have not decoded yet.
const pending = [];
class Image {
  constructor() { this.width = 1600; this.height = 1024; this.naturalWidth = 1600;
                  this.naturalHeight = 1024; this._src = ''; }
  set src(v) { this._src = v; if (v) pending.push(this); }
  get src() { return this._src; }
}
global.Image = Image;
// The stub's document drops its listeners; this page puts visibilitychange
// there, so they are kept for r.doc._on[type] to fire.
H.Doc.prototype.addEventListener = function (type, fn) {
  (this._on = this._on || {})[type] = (this._on[type] || []).concat([fn]);
};
function flush() { const p = pending.splice(0); p.forEach(i => i.onload && i.onload()); return p.length; }
const hop = () => new Promise(res => setImmediate(res));
// The slider's bar and handle get their real proportions: with every element
// the full pane, the handle was as wide as the bar and every press on it
// clamped to the first or last hour.
const r = H.run(fs.readFileSync(%(page)s, 'utf8'),
                {width: 1200, height: 800,
                 boxes: {timerBar: {x: 0, y: 760, width: 1200, height: 25},
                         slider: {x: 0, y: 760, width: 40, height: 25}}});
const W = r.window, E = id => W.FB_EL(id), S = () => W.FB_STATE();
const events = () => JSON.parse(W.FB_TAKE_EVENTS() || '[]');
const bar = () => r.el('timerBar');
const NEXT = %(next)s;
"""


def _run(page, body, tmp_path, next_state=None):
    node = shutil.which("node") or shutil.which("nodejs")
    if node is None:
        pytest.skip("node not installed")
    src = HARNESS % {"headless": json.dumps(HEADLESS), "page": json.dumps(page),
                     "next": json.dumps(next_state or {})} + body
    f = tmp_path / "drive.js"
    f.write_text(src, encoding="utf-8")
    r = subprocess.run([node, str(f)], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-3000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    d = tmp_path_factory.mktemp("modelpage")
    out = fb_model_web.emit(str(d / "model_page.html"), _state())
    assert out
    return out


# ---------------------------------------------------------------------------
# The grid and the hour on screen
# ---------------------------------------------------------------------------
def test_it_opens_on_the_first_built_hour_and_decodes_around_it(page, tmp_path):
    got = _run(page, """
      const s0 = S();
      const asked = pending.length;
      flush();
      r.settle();                          // draws ride requestAnimationFrame
      console.log(JSON.stringify({hour: s0.hour, built: s0.built, asked, decoded: S().decoded,
                                  draws: r.ops('cv').filter(o => o.op === 'drawImage').length}));
    """, tmp_path)
    assert got["hour"] == 0
    assert got["built"] == [0, 6, 12, 18]
    assert got["asked"] == 4, "the built frames near the hour were not asked for"
    assert got["decoded"] == [0, 6, 12, 18]
    assert got["draws"] >= 1, "the frame never reached the canvas"


def test_the_grid_marks_built_unbuilt_and_never_posted(page, tmp_path):
    got = _run(page, """
      const cls = h => E('fh' + h).className;
      console.log(JSON.stringify({c0: cls(0), c24: cls(24), c48: cls(48), head: E('hourhead').textContent,
                                  count: r.el('hourcount').textContent, incomplete: S().incomplete}));
    """, tmp_path)
    assert "selected" in got["c0"] and "unavailable" not in got["c0"]
    assert "unavailable" in got["c24"]
    assert "omit" in got["c48"], "a never-posted hour must be marked, not merely dim"
    assert got["head"] == "GFS", "with no cycle known the header is the model alone"
    assert got["count"] == "4 of 8 hours built · filling in · 1 not posted"
    assert got["incomplete"] is True, "a part-built fan wears COD's incomplete state"


def test_the_grid_header_names_the_cycle_cods_way(page, tmp_path):
    """COD's header cell reads 'MM/DD/YYYY HHZ MODEL'. The stamp comes from
    the card when a cycle is pinned and from the engine's sidecars otherwise,
    so 'Latest' still says which run it turned out to be."""
    st = _state(run_stamp="2026091606")
    got = _run(page, """
      W.FB_SET(NEXT);
      console.log(JSON.stringify({head: E('hourhead').textContent}));
    """, tmp_path, next_state=st)
    assert got["head"] == "09/16/2026 06Z GFS"


def test_clicking_a_lit_cell_shows_it_and_stops_the_loop(page, tmp_path):
    got = _run(page, """
      flush();
      W.FB_PLAY(true);
      const wasPlaying = S().playing;
      E('fh12').dispatch('click', {});
      const a = S();
      E('fh24').dispatch('click', {});   // not built: nowhere to go
      E('fh48').dispatch('click', {});   // never posted
      const b = S();
      console.log(JSON.stringify({wasPlaying, hourA: a.hour, playingA: a.playing, hourB: b.hour,
                                  handle: r.el('slider').textContent,
                                  sel12: E('fh12').classList.contains('selected'),
                                  sel0: E('fh0').classList.contains('selected'),
                                  ev: events().filter(e => e.kind === 'hour').map(e => e.value)}));
    """, tmp_path)
    assert got["wasPlaying"] is True
    assert got["hourA"] == 12 and got["playingA"] is False, "a grid click must stop the loop"
    assert got["hourB"] == 12, "an unbuilt or never-posted hour moved the page"
    assert got["handle"] == "012", "the handle's text is the hour, COD's way"
    assert got["sel12"] and not got["sel0"]
    assert got["ev"][-1] == 12, "Qt was not told which hour is on screen"


# ---------------------------------------------------------------------------
# The loop engine — COD's
# ---------------------------------------------------------------------------
def test_stepping_wraps_and_halts_the_loop(page, tmp_path):
    got = _run(page, """
      flush();
      W.FB_PLAY(true);
      E('stepNext').dispatch('click', {});
      const a = S();
      E('stepPrev').dispatch('click', {}); E('stepPrev').dispatch('click', {});
      const b = S();
      W.FB_KEY('ArrowRight');
      const c = S();
      W.FB_KEY('End'); const d = S().hour; W.FB_KEY('Home'); const e = S().hour;
      console.log(JSON.stringify({hourA: a.hour, playingA: a.playing, hourB: b.hour, hourC: c.hour, d, e}));
    """, tmp_path)
    assert got["hourA"] == 6 and got["playingA"] is False, "a step must stop the loop"
    assert got["hourB"] == 18, "stepping back off the first hour wraps to the last"
    assert got["hourC"] == 0, "stepping forward off the last hour wraps to the first"
    assert (got["d"], got["e"]) == (18, 0)


def test_play_walks_the_built_hours_at_the_rate_and_wraps_after_a_dwell(page, tmp_path):
    """The interval is armed for real (the harness fires a queued interval
    once per settle), then the engine is ticked by hand for the rest. The
    last frame does not wrap at once — COD holds it for a dwell, then goes
    home to the first and carries on."""
    got = _run(page, """
      flush();
      const seen = [];
      W.FB_KEY(' ');                       // Space plays
      const rate = S().rate;
      r.settle(); seen.push(S().hour);     // the real interval fired once
      W.FB_TICK(); seen.push(S().hour);
      W.FB_TICK(); seen.push(S().hour);
      W.FB_TICK(); seen.push(S().hour);    // past the last: a dwell is armed, the frame holds
      const held = S().playing, dwelling = S().dwelling;
      r.settle(); seen.push(S().hour);     // the dwell fires: home, and the loop runs on
      const playing = S().playing, dwelling2 = S().dwelling;
      W.FB_KEY(' ');                       // ...and stops
      console.log(JSON.stringify({seen, rate, held, dwelling, dwelling2, playing, stopped: !S().playing,
                                  btn: E('loopToggle').value}));
    """, tmp_path)
    assert got["rate"] == 100, "the default rate is 100 ms, COD's own default"
    assert got["seen"][:4] == [6, 12, 18, 18], "the last frame must HOLD for the dwell, not wrap at once"
    assert got["held"] is True, "the dwell is part of playing, not a stop"
    assert got["dwelling"] is True and got["dwelling2"] is False, "the state says when it is dwelling"
    assert got["seen"][4] in (0, 6), "after the dwell the loop goes home and carries on"
    assert got["playing"] is True and got["stopped"] is True
    assert got["btn"] == "stopped"


def test_a_running_loop_does_not_narrate_every_tick(page, tmp_path):
    """Qt keeps the hour as bookkeeping; a loop at 100 ms would be ten
    events a second saying so. It hears where the loop STOPPED, and every
    deliberate pick."""
    got = _run(page, """
      flush(); events();
      W.FB_PLAY(true); W.FB_TICK(); W.FB_TICK();
      const during = events();
      W.FB_PLAY(false);
      const after = events();
      console.log(JSON.stringify({during, after, hour: S().hour}));
    """, tmp_path)
    assert got["during"] == [], "the loop reported its ticks to Qt"
    assert got["after"] == [{"kind": "hour", "value": 12, "why": "stop"}]
    assert got["hour"] == 12


def test_a_hidden_page_stops_ticking_and_carries_on_when_seen(page, tmp_path):
    """Switched away from Products with a loop running, the interval kept
    ticking (Chromium throttles it to about a second): the decode window moved
    and another frame was decoded, every tick, for a pane nobody could see.
    Hidden, the loop's timers stop; it is still playing, and it carries on
    from the same hour when the page is seen again."""
    got = _run(page, """
      flush();
      const vis = hidden => { r.doc.hidden = hidden;
                              ((r.doc._on || {}).visibilitychange || []).forEach(f => f({})); };
      W.FB_PLAY(true);
      vis(true);
      const h0 = S().hour;
      r.settle(); r.settle();                  // an armed interval would fire here
      const hidden = S();
      W.FB_KEY('+');                           // a rate change re-arms: not while hidden
      r.settle();
      const still = S().hour;
      vis(false);
      r.settle();
      const seen = S();
      console.log(JSON.stringify({h0, hiddenHour: hidden.hour, hiddenPlaying: hidden.playing,
                                  still, seenHour: seen.hour, seenPlaying: seen.playing,
                                  btn: E('loopToggle').value}));
    """, tmp_path)
    assert got["hiddenHour"] == got["h0"] and got["still"] == got["h0"], \
        "the loop went on ticking on a hidden page"
    assert got["hiddenPlaying"] is True and got["btn"] == "started"
    assert got["seenPlaying"] is True and got["seenHour"] != got["h0"], \
        "the loop did not carry on when the page was seen again"


def test_the_rate_ladder_is_cods_minus_the_two_rungs_nobody_can_see(page, tmp_path):
    """COD's ladder runs 1000..10 ms; ours stops at 50. Every tick rasters a
    1600-px bitmap through a software canvas, and 25 and 10 ms were CPU
    spent on frames no monitor shows."""
    got = _run(page, """
      const seen = [S().rate];
      for (let i = 0; i < 3; i++) { W.FB_KEY('+'); seen.push(S().rate); }
      for (let i = 0; i < 6; i++) { W.FB_KEY('-'); seen.push(S().rate); }
      E('rateUp').dispatch('click', {}); seen.push(S().rate);
      console.log(JSON.stringify({seen, flash: r.el('rateChange').textContent,
                                  on: E('rate-500').classList.contains('on')}));
    """, tmp_path)
    assert got["seen"][:4] == [100, 50, 50, 50], "faster walks the ladder and clamps at 50"
    assert got["seen"][4:10] == [100, 250, 500, 1000, 1000, 1000]
    assert got["seen"][-1] == 500
    assert got["flash"] == "500ms"
    assert got["on"], "the settings panel does not show the rate in force"


def test_charts_forecast_has_no_generate_button_save_is_the_file(page, tmp_path):
    """'Generate F025 as a file' stood under the hour grid beside 💾 Save this
    hour, and both made the hour on screen as a file -- Save from the very
    frame being looked at, pinned to its cycle. On Charts the button is gone
    (2026-10-02); the Analysis side keeps its one button (↻ Render again) and
    a host that names a different thing to make keeps the still button."""
    ana = _state(key="Analysis:United States:Surface Analysis (MSLP)", mode="Analysis",
                 product="Surface Analysis (MSLP)", hours=[], built={}, skip=[])
    named = dict(_state(), labels={"genhour": "The broadcast version of this hour."})
    got = _run(page, """
      W.FB_SET(NEXT); flush(); r.settle();
      const charts = r.el('genhour').style.display;
      const save = r.el('saveToggle').style.display;
      W.FB_SET(NEXT.ana);
      const ana = {shown: r.el('genhour').style.display, text: r.el('genhour').textContent};
      W.FB_SET(NEXT.named);
      const named = {shown: r.el('genhour').style.display, text: r.el('genhour').textContent};
      W.FB_SET(NEXT);
      const back = r.el('genhour').style.display;
      console.log(JSON.stringify({charts, save, ana, named, back}));
    """, tmp_path, next_state=dict(_state(), ana=ana, named=named))
    assert got["charts"] == "none", "Charts › Forecast still offers Generate beside Save"
    assert got["save"] != "none", "Save this hour is the way to a file; it must stay"
    assert got["ana"] == {"shown": "", "text": "↻ Render again"}
    assert got["named"] == {"shown": "", "text": "Generate F000 as a file"}
    assert got["back"] == "none", "coming back from a host that names it left the button up"


def test_generate_with_no_hour_on_screen_names_the_hour_it_makes(page, tmp_path):
    """With nothing of the fan built there is no hour on screen, and 'Generate
    this hour' made whatever the Products card's hidden F-hr box held — F024
    by default, or a list typed there weeks ago — with nothing on the page
    saying so. The button names it, and offers nothing when the box is empty.
    (A host that shows the button -- labels.genhour -- is the one this is
    about; Charts does not.)"""
    lab = {"genhour": "On demand: a file on the Preview tab."}
    none = dict(built={}, output={"mode": "fan", "fhr": "24"}, labels=lab)
    got = _run(page, """
      const g = () => ({text: r.el('genhour').textContent, off: !!r.el('genhour').disabled});
      W.FB_SET(Object.assign({}, NEXT, NEXT.none)); events();
      const one = g();
      const shown = r.el('genhour').style.display;
      r.el('genhour').dispatch('click', {});
      const ev = events();
      W.FB_SET(Object.assign({}, NEXT, NEXT.none, {output: {mode: 'fan', fhr: '0, 24,48'}}));
      const many = g();
      W.FB_SET(Object.assign({}, NEXT, NEXT.none, {output: {mode: 'fan', fhr: ''}}));
      const empty = g();
      W.FB_SET(Object.assign({}, NEXT, {labels: NEXT.none.labels, output: {mode: 'fan', fhr: ''}}));
      const built = g();
      console.log(JSON.stringify({one, shown, ev, many, empty, built, hour: S().hour}));
    """, tmp_path, next_state=dict(_state(), none=none))
    assert got["shown"] == "", "a host that names the button must see it"
    assert got["one"] == {"text": "Generate F024 as a file", "off": False}
    assert got["ev"] == [{"kind": "generate", "what": "still", "hour": None}]
    assert got["many"] == {"text": "Generate 3 hours as files", "off": False}
    assert got["empty"]["off"] is True, "offered to make an hour it cannot name"
    assert got["built"] == {"text": "Generate F000 as a file", "off": False} and got["hour"] == 0


def test_play_with_fewer_than_two_built_hours_refuses(page, tmp_path):
    thin = _state(built={"0": "file:///fan/frame_000.web.jpg"})
    got = _run(page, """
      W.FB_SET(NEXT);
      W.FB_PLAY(true);
      console.log(JSON.stringify({playing: S().playing, status: r.el('status').textContent,
                                  loadRequired: E('loopToggle').classList.contains('loadRequired')}));
    """, tmp_path, next_state=thin)
    assert got["playing"] is False
    assert "build" in got["status"].lower()
    assert got["loadRequired"] is True, "COD's orange play button: hours have to be made first"


def test_a_lit_hour_that_will_not_load_says_so_instead_of_wearing_the_last_chart(page, tmp_path):
    """The page learns a frame is gone (the preview scratch cleared under it)
    only when the load fails. It used to keep the previous hour's chart up
    under the new hour's label, with 'Loading: 100%' over it for good, and
    never tried that URL again. It says which hour could not be read, marks
    the cell, and the next push tries again."""
    got = _run(page, """
      const fail = re => { const i = pending.findIndex(im => re.test(im.src));
                           const im = pending.splice(i, 1)[0]; im.onerror && im.onerror(); };
      fail(/frame_018/);
      flush(); r.settle();
      E('fh12').dispatch('click', {}); r.settle();
      const before = r.ops('cv').filter(o => o.op === 'drawImage').length;
      const pg0 = r.ops('progress').length;
      E('fh18').dispatch('click', {}); r.settle();
      const cv = r.ops('cv').slice();
      const lastDraw = cv.map(o => o.op).lastIndexOf('drawImage');
      const lastClear = cv.map(o => o.op).lastIndexOf('clearRect');
      const loading = r.ops('progress').slice(pg0).filter(o => o.op === 'fillText'
                         && String(o.args[0]).indexOf('Loading') >= 0).length;
      const said = r.el('emptyMsg').textContent, shown = r.el('emptyMsg').classList.contains('show');
      const cell = E('fh18').classList.contains('err');
      const retries0 = pending.filter(im => /frame_018/.test(im.src)).length;
      W.FB_SET(NEXT);                               // the next push tries again...
      const retries1 = pending.filter(im => /frame_018/.test(im.src)).length;
      flush(); r.settle();                          // ...and this time it loads
      console.log(JSON.stringify({hour: S().hour, before, drawnAfter: cv.filter(o => o.op === 'drawImage').length,
                                  clearedLast: lastClear > lastDraw, loading, said, shown, cell,
                                  retries0, retries1, gone: r.el('emptyMsg').classList.contains('show'),
                                  decoded: S().decoded}));
    """, tmp_path, next_state=_state())
    assert got["hour"] == 18
    assert got["clearedLast"], "the previous hour's chart stayed up under F018's label"
    assert got["drawnAfter"] == got["before"], "something was drawn for an hour that has no picture"
    assert got["loading"] == 0, "'Loading: 100%' over a frame that failed"
    assert got["shown"] and got["said"].startswith("F018 could not be read")
    assert got["cell"], "the grid still shows F018 as an ordinary lit hour"
    assert got["retries0"] == 0 and got["retries1"] == 1, "a push did not try the frame again"
    assert got["gone"] is False and 18 in got["decoded"]


# ---------------------------------------------------------------------------
# The slider: drag pauses and resumes, a press on the bar jumps
# ---------------------------------------------------------------------------
def test_a_press_on_the_bar_jumps_and_a_drag_resumes_the_loop(page, tmp_path):
    got = _run(page, """
      flush();
      W.FB_PLAY(true);
      // the bar is 1200 wide under the harness, the handle 40; hours 0,6,12,18
      const left = r.el('timerBar').getBoundingClientRect().left;
      const right = left + 1200 - 25;
      bar().dispatch('mousedown', {clientX: right, clientY: 5, preventDefault(){}});
      const mid = S();                       // paused, handle at the far end
      // the handle's centre travels 20..1180 over the WHOLE window, 0-48/6:
      // nine places, 145 px apart, of which 0-18 are built (2026-09-28: the
      // bar shows the fan, so an hour sits at its own place along it)
      r.fire('mousemove', {clientX: left + 20 + 1160 * 1 / 8, clientY: 5});
      const third = S().hour;
      r.fire('mousemove', {clientX: left + 20 + 1160 * 2 / 8 + 30, clientY: 5});
      const twoThirds = S().hour;
      // over the stretch still to build: the nearest hour that is there
      r.fire('mousemove', {clientX: left + 20 + 1160 * 6 / 8, clientY: 5});
      const unbuilt = S().hour;
      const handle = parseFloat(r.el('slider').style.left);
      r.fire('mousemove', {clientX: 20, clientY: 5});
      const moved = S().hour;
      r.fire('mouseup', {});
      const after = S();
      console.log(JSON.stringify({hourMid: mid.hour, pausedMid: mid.playing,
                                  third, twoThirds, unbuilt, handle, moved,
                                  resumed: after.playing}));
    """, tmp_path)
    assert got["hourMid"] == 18, "a press on the bar must jump the handle to the cursor"
    assert got["pausedMid"] is False, "a hand on the bar pauses the loop (the button reads stopped, COD's way)"
    assert got["third"] == 6 and got["twoThirds"] == 12, (
        "the handle arithmetic does not place an hour where the window puts it: %r"
        % (got,))
    assert got["unbuilt"] == 18, "a press past the built hours lands on the nearest built one"
    assert got["handle"] == round(1160 * 3 / 8), \
        "the handle is not over its own hour's square of the track"
    assert got["moved"] == 0, "dragging the handle scrubs the built hours"
    assert got["resumed"] is True, "releasing the handle resumes a loop that was running"


# ---------------------------------------------------------------------------
# The bar is the fan (2026-09-28): a square per hour of the window, built /
# still to build / not posted, a line where each UTC day starts, and the
# hour, its valid time and its state under the pointer
# ---------------------------------------------------------------------------
def test_the_bar_lays_out_every_hour_of_the_window(page, tmp_path):
    got = _run(page, """
      const kids = r.el('track').children;
      const squares = kids.filter(k => /\\btk\\b/.test(k.className));
      const days = kids.filter(k => k.className === 'day');
      console.log(JSON.stringify({
        kinds: squares.map(k => k.className.replace('tk ', '')),
        styles: squares.map(k => [k.style.left, k.style.width]),
        days: days.length}));
    """, tmp_path)
    # hours 0-48/6: 0-18 built, 24-42 still to build, 48 not posted -- one
    # run each (a square per hour left hairline seams between them)
    assert got["kinds"] == ["b", "m", "s"], got["kinds"]
    (l0, w0), (l1, w1), (l2, w2) = got["styles"]
    assert l0 == "calc(0px)", "the first run does not reach the bar's left edge"
    # the built run ends halfway between F018 (4th of 9) and F024, where the
    # next one starts; the last reaches the bar's right edge
    assert w0 == "calc((20px + (100% - 40px) * 0.4375) - (0px))", w0
    assert l1 == "calc(20px + (100% - 40px) * 0.4375)", l1
    assert w2.startswith("calc((100%)"), w2
    assert got["days"] == 0, "no run stamp, no valid times, no day lines"


def test_a_push_that_changes_nothing_leaves_the_track_alone(page, tmp_path):
    """Qt pushes the whole state on every change; rebuilding the track each
    time restarted the missing hours' orange warning on every status line."""
    got = _run(page, """
      const before = r.el('track').children.slice();
      W.FB_SET(Object.assign({}, NEXT, {status: 'said something', status_seq: 7}));
      const same = r.el('track').children.every((k, i) => k === before[i]);
      W.FB_SET(Object.assign({}, NEXT, {built: Object.assign({}, NEXT.built,
               {'24': 'file:///fan/frame_024.web.jpg'})}));
      const kinds = r.el('track').children.filter(k => /\\btk\\b/.test(k.className))
                     .map(k => k.className.replace('tk ', ''));
      console.log(JSON.stringify({same, kinds}));
    """, tmp_path, next_state=_state())
    assert got["same"], "a push that changed nothing rebuilt the track"
    assert got["kinds"] == ["b", "m", "s"], got["kinds"]


def test_day_lines_and_the_pointer_say_when(page, tmp_path):
    got = _run(page, """
      W.FB_SET(NEXT);
      const kids = r.el('track').children;
      const caps = kids.filter(k => k.className === 'dayl').map(k => k.textContent);
      const lines = kids.filter(k => k.className === 'day').length;
      const left = r.el('timerBar').getBoundingClientRect().left;
      bar().dispatch('mousemove', {clientX: left + 20 + 1160 * 6 / 8, clientY: 5});
      const tip = r.el('tbTip').textContent;
      bar().dispatch('mouseleave', {});
      console.log(JSON.stringify({caps, lines, tip, gone: r.el('tbTip').textContent}));
    """, tmp_path, next_state=_state(run_stamp="2026092812"))
    # F000 is 12Z Mon 28 Sep: 00Z Tue 29 is F012, 00Z Wed 30 is F036
    assert got["lines"] == 2 and got["caps"] == ["Tue 29", "Wed 30"], got
    assert got["tip"].startswith("F036 · Wed 30 Sep 0000Z"), got["tip"]
    assert got["tip"].endswith("· not built yet"), got["tip"]
    assert got["gone"] == ""


# ---------------------------------------------------------------------------
# The state push is a merge
# ---------------------------------------------------------------------------
def test_a_landed_piece_lights_squares_without_disturbing_the_loop(page, tmp_path):
    more = _state(built={str(h): f"file:///fan/frame_{h:03d}.web.jpg"
                         for h in (0, 6, 12, 18, 24, 30)})
    got = _run(page, """
      flush();
      E('fh12').dispatch('click', {});
      W.FB_PLAY(true);
      W.FB_SET(NEXT);
      const s = S();
      const pulsed = !s.incomplete;          // the warning is re-armed for a frame...
      r.settle();
      console.log(JSON.stringify({hour: s.hour, playing: s.playing, built: s.built,
                                  lit24: !E('fh24').classList.contains('unavailable'),
                                  count: r.el('hourcount').textContent,
                                  pulsed, incomplete: S().incomplete}));
    """, tmp_path, next_state=more)
    assert got["hour"] == 12 and got["playing"] is True, "the same fan with more hours must not reset the view"
    assert got["built"] == [0, 6, 12, 18, 24, 30] and got["lit24"]
    assert got["count"].startswith("6 of 8")
    assert got["pulsed"] and got["incomplete"], \
        "a landed piece must re-arm COD's ten-second warning, then wear it again"


def test_a_different_product_keeps_the_hour_and_resumes_the_loop(page, tmp_path):
    """COD falls to F000 only when the hour is absent from the new run. A
    reader comparing two parameters at F012 stays at F012; a loop that was
    running picks up again once the new frame is decoded; and where the new
    fan lacks the hour, the nearest built one is shown."""
    other = _state(key="fan:forecast_maps.py vort500 --model gfs", product="500 mb Relative Vorticity",
                   group="Upper Air",
                   built={str(h): f"file:///fan2/frame_{h:03d}.web.jpg" for h in (6, 12)})
    far = _state(key="fan:forecast_maps.py temp2m --model gfs", product="2 m Temperature",
                 built={str(h): f"file:///fan3/frame_{h:03d}.web.jpg" for h in (0, 30)})
    got = _run(page, """
      flush();
      E('fh12').dispatch('click', {});
      W.FB_PLAY(true);
      r.settle();
      const ops0 = r.ops('cv').length;
      W.FB_SET(NEXT.other);
      r.settle();                           // the draw that follows the switch
      const clears = r.ops('cv').slice(ops0).filter(o => o.op === 'clearRect').length;
      const s = S();
      const gen = r.el('genhour').textContent;
      const sel = E('prod-500_mb_Relative_Vorticity').classList.contains('selected');
      flush();                              // the new fan's frames decode...
      const s2 = S();                       // ...and the loop picks up again
      W.FB_SET(NEXT.far);
      const s3 = S();
      console.log(JSON.stringify({hour: s.hour, playing: s.playing, resume: s.resume, built: s.built,
                                  openGroup: s.openGroup, head: E('hourhead').textContent,
                                  gen, sel, clears,
                                  playing2: s2.playing, hour3: s3.hour, playing3: s3.playing}));
    """, tmp_path, next_state={"other": other, "far": far})
    assert got["clears"] == 0, \
        "the last picture must stay up until the new product's frame has decoded"
    assert got["hour"] == 12, "the hour on screen is in the new fan too; it must not fall to its first"
    assert got["playing"] is False and got["resume"] is True, \
        "a product change pauses the loop until the new frame is there"
    assert got["playing2"] is True, "the loop did not resume once the new frame decoded"
    assert got["openGroup"] == "Upper Air", "the selected product's accordion is the open one"
    assert got["head"] == "GFS" and got["gen"] == "Generate F012 as a file"
    assert got["sel"]
    assert got["hour3"] == 0, "with the hour absent the page shows the nearest built one"
    assert got["playing3"] is False


def test_the_same_answer_said_twice_is_flashed_twice(page, tmp_path):
    """The page flashed a status only when its TEXT changed, so a second
    Save of the same hour ('Saving F024…', then the identical 'Saved F024')
    never confirmed. It flashes each thing said, by its number, and a push
    that only carries the same numbered sentence again is not news."""
    got = _run(page, """
      const st = () => { const t = r.el('status').textContent; r.el('status').textContent = ''; return t; };
      st();
      W.FB_SET(Object.assign({}, NEXT, {status: 'Saved F006', status_seq: 1}));
      const a = st();
      W.FB_SET(Object.assign({}, NEXT, {status: 'Saved F006', status_seq: 1}));
      const b = st();
      W.FB_SET(Object.assign({}, NEXT, {status: 'Saved F006', status_seq: 2}));
      const c = st();
      W.FB_SET(Object.assign({}, NEXT, {status: '', status_seq: 2}));
      const d = st();
      console.log(JSON.stringify({a, b, c, d}));
    """, tmp_path, next_state=_state())
    assert got == {"a": "Saved F006", "b": "", "c": "Saved F006", "d": ""}


def test_qts_view_hint_is_taken_once_and_never_from_the_baked_payload(page, tmp_path):
    """After a reload (a re-baked template, a crash) the load handler's push
    says which hour the page had. The baked payload never carries one, the
    first push that does is honoured, and a later one is ignored."""
    got = _run(page, """
      const h0 = S().hour;
      W.FB_SET(Object.assign({}, NEXT, {view: {hour: 18}}));
      const h1 = S().hour;
      W.FB_SET(Object.assign({}, NEXT, {view: {hour: 6}}));
      const h2 = S().hour;
      console.log(JSON.stringify({h0, h1, h2}));
    """, tmp_path, next_state=_state())
    assert got == {"h0": 0, "h1": 18, "h2": 18}


def test_analysis_mode_has_no_hours_and_says_its_chart_lands_here(page, tmp_path):
    """The analysis rota makes the chart and it lands ON THIS PAGE (Evan,
    2026-09-18: "shown in the same tab here") — the empty pane says what the
    rota said, never "Preview tab", and the one button renders it again."""
    ana = _state(key="Analysis:United States:Surface Analysis (MSLP)", mode="Analysis",
                 product="Surface Analysis (MSLP)", hours=[], built={}, skip=[],
                 empty="Surface Analysis (MSLP) renders in the background and appears here.")
    got = _run(page, """
      W.FB_SET(NEXT);
      W.FB_KEY(' ');
      events();
      r.el('genhour').dispatch('click', {});
      console.log(JSON.stringify({playing: S().playing, msg: r.el('emptyMsg').textContent,
                                  controls: r.el('controls').style.display,
                                  grid: r.el('fcsthrs').style.display,
                                  gen: r.el('genhour').textContent,
                                  loopBtn: r.el('genloop').style.display,
                                  ev: events(),
                                  brand: r.el('brandKind').textContent}));
    """, tmp_path, next_state=ana)
    assert got["playing"] is False
    assert "Preview" not in got["msg"] and "appears here" in got["msg"]
    assert got["controls"] == "none" and got["grid"] == "none"
    assert got["gen"] == "↻ Render again" and got["loopBtn"] == "none", \
        "Analysis has one thing to make; the loop button belongs to Forecast"
    assert got["ev"] == [{"kind": "generate", "what": "analysis"}]
    # The pair that used to light is a Qt control now (the row above this
    # page), so the brand is what names the side on the page itself.
    assert got["brand"] == "Analysis"


# ---------------------------------------------------------------------------
# Every pick is an event for Qt
# ---------------------------------------------------------------------------
def test_the_analysis_side_offers_only_what_works_there(page, tmp_path):
    """On the Analysis side the settings, key sheet and save icons stood over
    the 'made, not browsed' message with their shortcuts advertised, and every
    one of those keys did nothing there. They are the Forecast side's; the
    region map works on both sides, by icon and by M."""
    ana = _state(key="Analysis:United States:Surface Analysis (MSLP)", mode="Analysis",
                 product="Surface Analysis (MSLP)", hours=[], built={}, skip=[])
    got = _run(page, """
      const shown = () => ['mapToggle', 'settingsToggle', 'helpToggle', 'saveToggle']
          .filter(id => r.el(id).style.display !== 'none');
      const fc = shown();
      W.FB_KEY('o');
      W.FB_SET(NEXT);
      const an = shown(), panel = r.el('settings').classList.contains('show');
      events();
      W.FB_KEY('m'); W.FB_KEY('d'); W.FB_KEY('o');
      const ev = events();
      console.log(JSON.stringify({fc, an, panel, ev, settings: r.el('settings').classList.contains('show')}));
    """, tmp_path, next_state=ana)
    assert got["fc"] == ["mapToggle", "settingsToggle", "helpToggle", "saveToggle"]
    assert got["an"] == ["mapToggle"], got["an"]
    assert got["panel"] is False, "the Forecast settings stayed open over the Analysis side"
    assert got["ev"] == [{"kind": "map"}], "M must open the region map on either side"
    assert got["settings"] is False


def test_an_analysis_chart_on_screen_can_be_saved_and_says_when_it_is_rendering(page, tmp_path):
    """With a chart up on the Analysis side, 💾 (and D) keep it; and while
    the rota renders its replacement the button is busy and says so."""
    ana = _state(key="Analysis:United States:Surface Analysis (MSLP)", mode="Analysis",
                 product="Surface Analysis (MSLP)", hours=[], skip=[],
                 built={"0": "file:///x/mslp.png?v=1"},
                 building="Rendering Surface Analysis (MSLP)…",
                 rota="building", rota_hint="Rendering Surface Analysis (MSLP)…")
    got = _run(page, """
      W.FB_SET(NEXT);
      events();
      W.FB_KEY('d');
      console.log(JSON.stringify({save: r.el('saveToggle').style.display,
                                  label: r.el('saveLabel').textContent,
                                  gen: r.el('genhour').textContent,
                                  off: r.el('genhour').disabled,
                                  why: r.el('why').textContent,
                                  msg: r.el('emptyMsg').textContent,
                                  ev: events()}));
    """, tmp_path, next_state=ana)
    assert got["save"] != "none" and got["label"] == "Save this chart"
    assert got["gen"] == "↻ Rendering…" and got["off"] is True
    assert "Rendering" in got["why"] and got["msg"] == ""
    assert got["ev"] == [{"kind": "save", "hour": 0}]


def test_the_sector_picker_is_on_the_analysis_side_too(page, tmp_path):
    """The Analysis chart is drawn from its row's sector; with the picker
    hidden there, a Southeast chart stood under "United States"."""
    ana = _state(mode="Analysis", key="Analysis:United States:NW:x", sector="NW")
    got = _run(page, """
      W.FB_SET(NEXT.ana); events();
      const shown = !r.el('sectorRow').classList.contains('hidden');
      const value = r.el('sector').value;
      r.el('sector').value = 'CONUS'; r.el('sector').dispatch('change', {});
      const ev = events();
      W.FB_SET(Object.assign({}, NEXT.ana, {sectors: []}));
      console.log(JSON.stringify({shown, value, ev,
                                  none: r.el('sectorRow').classList.contains('hidden')}));
    """, tmp_path, next_state={"ana": ana})
    assert got["shown"] and got["value"] == "NW"
    assert got["ev"] == [{"kind": "sector", "value": "CONUS"}]
    assert got["none"], "a region with nothing to choose shows no picker"


def test_the_sidebar_only_asks_it_never_decides(page, tmp_path):
    got = _run(page, """
      events();
      E('model-HRRR').dispatch('click', {});
      E('qm-HRRR').dispatch('click', {});
      E('prod-500_mb_Relative_Vorticity').dispatch('click', {});
      r.el('region').value = 'Europe'; r.el('region').dispatch('change', {});
      r.el('sector').value = 'NW'; r.el('sector').dispatch('change', {});
      r.el('step').value = '3'; r.el('step').dispatch('change', {});
      r.el('winhi').value = '120'; r.el('winhi').dispatch('change', {});
      r.el('runSelect').dispatch('click', {});
      E('run-12Z_Wed_16_Sep').dispatch('click', {});
      E('runReload').dispatch('click', {});
      r.el('buildbtn').dispatch('click', {});
      r.el('genhour').dispatch('click', {});
      r.el('genloop').dispatch('click', {});      // opens the loop maker
      r.el('loopmake').dispatch('click', {});     // ...which is what asks
      E('fan-off').dispatch('click', {});
      E('fronts-on').dispatch('click', {});
      r.el('mapToggle').dispatch('click', {});
      W.FB_KEY('d');
      const ev = events();
      console.log(JSON.stringify({ev, model: S().model, product: S().product, mode: S().mode,
                                  again: W.FB_TAKE_EVENTS()}));
    """, tmp_path)
    kinds = [e["kind"] for e in got["ev"]]
    assert kinds == ["model", "model", "param", "region", "sector", "step", "window",
                     "runs_open", "run", "runs_open", "build", "generate", "generate",
                     "fan", "fronts", "map", "save"], kinds
    assert got["ev"][0]["value"] == "HRRR"
    assert got["ev"][2] == {"kind": "param", "group": "Upper Air", "label": "500 mb Relative Vorticity"}
    assert got["ev"][3]["value"] == "Europe" and got["ev"][4]["value"] == "NW"
    assert got["ev"][5]["value"] == "3" and got["ev"][6] == {"kind": "window", "lo": 0, "hi": 120}
    assert got["ev"][7] == {"kind": "runs_open"}
    assert got["ev"][8]["value"] == "12Z Wed 16 Sep"
    assert got["ev"][9] == {"kind": "runs_open", "force": True}, "↻ in the run panel must look again"
    assert got["ev"][11] == {"kind": "generate", "what": "still", "hour": 0}, \
        "Generate must say WHAT it makes — the hour on screen as a chart"
    assert got["ev"][12] == {"kind": "generate", "what": "fan", "lo": 0, "hi": 42,
                             "step": 6, "fps": 8, "look": "minimal"}, \
        "the loop must carry the frames and the rate the reader picked"

    assert got["ev"][13] == {"kind": "fan", "value": False}
    assert got["ev"][14] == {"kind": "fronts", "value": True}
    assert got["ev"][16]["hour"] == 0
    # ...and nothing on the page changed its own mind: the state is Qt's.
    assert (got["model"], got["product"], got["mode"]) == ("GFS", "Surface Forecast (MSLP)", "Forecast")
    assert got["again"] is None, "the queue was not drained by the take"


def test_models_and_runs_go_quiet_where_the_card_says_so(page, tmp_path):
    off = _state(model_enabled=False, runs={"items": ["Latest"], "current": "Latest",
                                            "enabled": False, "tip": "CONUS-engine choice"},
                 fronts={"on": False, "enabled": False})
    got = _run(page, """
      W.FB_SET(NEXT);
      events();
      E('model-HRRR').dispatch('click', {});
      E('fronts-on').dispatch('click', {});
      console.log(JSON.stringify({ev: events(), runDisabled: r.el('runSelect').disabled,
                                  tip: r.el('runSelect').title,
                                  off: E('model-HRRR').classList.contains('off'),
                                  qmOff: E('qm-HRRR').disabled,
                                  frontsOff: E('fronts-on').disabled}));
    """, tmp_path, next_state=off)
    assert got["ev"] == [], "a disabled model row or fronts switch still sent a pick"
    assert got["runDisabled"] is True and "CONUS" in got["tip"]
    assert got["off"] and got["qmOff"] and got["frontsOff"]


def test_a_failed_cycle_listing_is_said_in_the_run_panel(page, tmp_path):
    """Offline, opening Select Run ended in a modal dialog minutes later. The
    host keeps the failure for the panel, which says it where it was asked
    and offers another try."""
    st = _state(runs={"items": [{"label": "Latest", "stamp": ""}], "current": "Latest",
                      "enabled": True, "tip": "t", "loading": False,
                      "error": "Couldn't list hrrr cycles: URLError: timed out"})
    got = _run(page, """
      W.FB_SET(NEXT);
      events();
      E('runReload').dispatch('click', {});
      const said = E('runError') ? E('runError').textContent : '';
      const again = E('runReload').textContent;
      const ev = events();
      W.FB_SET(Object.assign({}, NEXT, {runs: Object.assign({}, NEXT.runs, {error: ''})}));
      console.log(JSON.stringify({said, again, ev, after: E('runReload').textContent}));
    """, tmp_path, next_state=st)
    assert "timed out" in got["said"]
    assert got["again"] == "↻ try again" and got["after"] == "↻ list the cycles again"
    assert got["ev"] == [{"kind": "runs_open", "force": True}]


def test_the_run_panel_is_cods_per_date_table(page, tmp_path):
    """One date heading per date, the cycles as cells newest-RIGHTMOST in a
    row that wraps (an hourly model's day is three nav columns wide; c2ac3c7),
    the pinned one selected and the newest marked; 'Latest' stands alone
    above."""
    runs = {"items": [{"label": "Latest", "stamp": ""},
                      {"label": "12Z Wed 16 Sep", "stamp": "2026091612"},
                      {"label": "06Z Wed 16 Sep", "stamp": "2026091606"},
                      {"label": "18Z Tue 15 Sep", "stamp": "2026091518"}],
            "current": "06Z Wed 16 Sep", "enabled": True, "tip": "t", "loading": False}
    st = _state(runs=runs, run_stamp="2026091606")
    got = _run(page, """
      W.FB_SET(NEXT);
      const p = E('runPanel');
      const rows = p.children.filter(d => /\\b(rundate|runcells)\\b/.test(d.className))
                             .map(d => /\\brundate\\b/.test(d.className) ? [d.textContent]
                                                                       : d.children.map(c => c.textContent));
      events();
      E('run-2026091612').dispatch('click', {});
      console.log(JSON.stringify({rows, latest: !!E('run-Latest'),
                                  newest: E('run-2026091612').classList.contains('current'),
                                  selected: E('run-2026091606').classList.contains('selected'),
                                  pill: r.el('currun').textContent, ev: events()}));
    """, tmp_path, next_state=st)
    assert got["rows"] == [["09/16/26"], ["06Z", "12Z"], ["09/15/26"], ["18Z"]], \
        "dates newest first, cycles newest rightmost, a short day is its own row"
    assert got["latest"] and got["newest"] and got["selected"]
    assert got["pill"] == "06Z Wed 16 Sep 50%", "the pill names the pinned cycle and how much of it is built"
    assert got["ev"] == [{"kind": "run", "value": "12Z Wed 16 Sep"}]


# ---------------------------------------------------------------------------
# Readout, keys, panels, decode window
# ---------------------------------------------------------------------------
def test_the_readout_scales_the_sidecar_onto_the_proxy(page, tmp_path):
    """The sidecar's axes box is in the FULL frame's pixels (3600 wide); the
    page draws a 1600-px proxy, so the box is scaled by native/proxy. And
    the readout is COD's tooltip: it rides with the cursor."""
    got = _run(page, """
      flush();
      W.FB_FIT();
      const s = S();
      // the centre of the axes box, in frame pixels, is native (1800, 1150)
      // -> proxy (800, 511) -> screen through the fit transform
      const scale = s.scale;
      const stage = r.el('stage').getBoundingClientRect();
      // fit: tx = (1200 - 1600*scale)/2, ty = (800 - 1024*scale)/2
      const tx = (1200 - 1600 * scale) / 2, ty = (800 - 1024 * scale) / 2;
      const px = 800 * scale + tx + stage.left, py = 511.1 * scale + ty + stage.top;
      r.el('stage').dispatch('mousemove', {clientX: px, clientY: py});
      const mid = r.el('readout').textContent, left = r.el('readout').style.left;
      r.el('stage').dispatch('mousemove', {clientX: stage.left + 1, clientY: stage.top + 1});
      const corner = r.el('readout').textContent;
      console.log(JSON.stringify({mid, corner, scale, left}));
    """, tmp_path)
    assert got["mid"].startswith("37.5") and "95.00°W" in got["mid"], got["mid"]
    assert got["corner"] == "", "outside the axes box the readout must go quiet"
    assert re.match(r"^\d+px$", got["left"]), "the readout must follow the cursor"


def test_the_picture_is_fit_and_nothing_wheels_or_drags_it(page, tmp_path):
    """Evan, 2026-09-19, with a chart wheeled down to a thumbnail in a corner
    of a black pane: "prevent it from being able to be zoomed out on like
    that. the zooming in may be a bit on the silly side too seeing how
    there's drill down sections within CONUS on this now". The wheel went from
    a twentieth of the fit to twelve times it because the frames could not be
    read AT the fit; they are drawn for the pane now (fb_pane). So the
    picture is the fit: the wheel, a drag, a double-click and [ ] change
    nothing, and a resized pane is simply fit again."""
    got = _run(page, """
      flush(); r.settle();
      const st = r.el('stage');
      const fitOf = (w, h) => Math.min(w / S().natW, h / S().natH);
      const a = S();
      for (let i = 0; i < 6; i++) st.dispatch('wheel', {clientX: 300, clientY: 250, deltaY: 1});
      for (let i = 0; i < 6; i++) st.dispatch('wheel', {clientX: 300, clientY: 250, deltaY: -1});
      st.dispatch('mousedown', {clientX: 300, clientY: 250, button: 0});
      r.fire('mousemove', {clientX: 420, clientY: 330});
      r.fire('mouseup', {});
      st.dispatch('dblclick', {});
      r.fire('keydown', {key: '[', preventDefault() {}}); r.fire('keydown', {key: ']', preventDefault() {}}); r.settle();
      const b = S();
      st.box = {x: 0, y: 0, width: 900, height: 560};
      r.fire('resize'); r.settle();
      const c = S();
      console.log(JSON.stringify({a: [a.scale, a.tx, a.ty], b: [b.scale, b.tx, b.ty],
                                  fitA: fitOf(1200, 800), scaleC: c.scale, fitC: fitOf(900, 560),
                                  help: r.el('help').textContent}));
    """, tmp_path)
    assert abs(got["a"][0] - got["fitA"]) < 1e-9, "the picture did not open at the fit"
    assert got["b"] == got["a"], "something still zooms or pans the picture"
    assert abs(got["scaleC"] - got["fitC"]) < 1e-9, "a resized pane was not fit again"
    assert "oom" not in got["help"], "the help still offers a zoom"


def test_the_picture_is_never_blown_up_past_its_real_pixels(page, tmp_path):
    """On a pane larger than the chart the fit would enlarge it, and an
    enlarged raster is soft type again. It sits at one to one instead: the
    FULL frame's pixels (the sidecar's `native`), since the page may be
    drawing a smaller proxy of it."""
    got = _run(page, """
      flush(); r.settle();
      const st = r.el('stage');
      st.box = {x: 0, y: 0, width: 9000, height: 6000};
      r.fire('resize'); r.settle();
      const s = S();
      console.log(JSON.stringify({scale: s.scale, natW: s.natW, tx: s.tx}));
    """, tmp_path)
    # the fixture's frames are 1600 px proxies of 3600 px frames: 2.25 at most
    assert abs(got["scale"] - 3600 / 1600) < 1e-9, got
    assert abs(got["tx"] - (9000 - 1600 * got["scale"]) / 2) < 1e-6, "not centered"


def test_keys_open_panels_and_escape_closes_them(page, tmp_path):
    got = _run(page, """
      W.FB_KEY('o'); const a = r.el('settings').classList.contains('show');
      W.FB_KEY('?'); const b = r.el('help').classList.contains('show'), b2 = r.el('settings').classList.contains('show');
      W.FB_KEY('Escape'); const c = r.el('help').classList.contains('show');
      r.el('settingsToggle').dispatch('click', {}); const d = r.el('settings').classList.contains('show');
      r.el('settingsClose').dispatch('click', {}); const e = r.el('settings').classList.contains('show');
      console.log(JSON.stringify({a, b, b2, c, d, e}));
    """, tmp_path)
    assert got["a"] and got["b"] and not got["b2"], "one panel at a time"
    assert not got["c"] and got["d"] and not got["e"]


def test_the_settings_window_apply_sends_step_and_window_together(page, tmp_path):
    got = _run(page, """
      events();
      r.el('setlo').value = '6'; r.el('sethi').value = '96'; r.el('setstep').value = '3';
      r.el('setwin').dispatch('click', {});
      console.log(JSON.stringify({ev: events()}));
    """, tmp_path)
    assert got["ev"] == [{"kind": "step", "value": "3"}, {"kind": "window", "lo": 6, "hi": 96}]


def test_a_state_push_never_overwrites_a_window_being_typed(page, tmp_path):
    """While a fan fills a push lands every few seconds, and each one
    rewrote the hour-window boxes from Qt's window: 'From 12 to 240, every
    3' went back to 0/48/6 before Apply, and Apply sent the old window. What
    is typed stays until it is applied or the panel is closed; a box with
    focus is left alone; an untouched box still follows Qt."""
    more = _state(built={str(h): f"file:///fan/frame_{h:03d}.web.jpg" for h in (0, 6, 12, 18, 24)})
    moved = _state(window=[6, 96])
    got = _run(page, """
      const v = id => String(r.el(id).value);
      events();
      W.FB_KEY('o');
      r.el('setlo').value = '12'; r.el('setlo').dispatch('input', {});
      r.el('sethi').value = '240'; r.el('sethi').dispatch('input', {});
      r.el('setstep').value = '3'; r.el('setstep').dispatch('change', {});
      W.FB_SET(NEXT.more);                     // a landed hour
      const kept = [v('setlo'), v('sethi'), v('setstep')];
      r.el('setwin').dispatch('click', {});
      const applied = events();
      // the sidebar box: typed, pushed over, then committed
      r.el('winhi').value = '120'; r.el('winhi').dispatch('input', {});
      W.FB_SET(NEXT.more);
      const hiKept = v('winhi');
      r.el('winhi').dispatch('change', {});
      const hiSent = events();
      r.el('winhi').dispatch('blur', {});
      W.FB_SET(NEXT.moved);
      const hiFollows = v('winhi');
      // typed and never applied: the closed panel discards it
      W.FB_KEY('o');
      r.el('setlo').value = '30'; r.el('setlo').dispatch('input', {});
      W.FB_KEY('Escape');
      W.FB_SET(NEXT.more);
      const discarded = v('setlo');
      // a box with focus is the reader's, typed or not; its neighbor follows Qt
      W.FB_KEY('o');
      r.doc.activeElement = r.el('sethi');
      r.el('sethi').value = '9';
      W.FB_SET(NEXT.moved);
      const focused = [v('setlo'), v('sethi')];
      console.log(JSON.stringify({kept, applied, hiKept, hiSent, hiFollows, discarded, focused}));
    """, tmp_path, next_state={"more": more, "moved": moved})
    assert got["kept"] == ["12", "240", "3"], "a push overwrote what was being typed"
    assert got["applied"] == [{"kind": "step", "value": "3"}, {"kind": "window", "lo": 12, "hi": 240}]
    assert got["hiKept"] == "120"
    assert got["hiSent"] == [{"kind": "window", "lo": 0, "hi": 120}]
    assert got["hiFollows"] == "96", "once committed the box follows Qt again"
    assert got["discarded"] == "0", "a window typed and never applied outlived its panel"
    assert got["focused"] == ["6", "9"]


def test_only_a_window_of_frames_stays_decoded(page, tmp_path):
    """Ours are 3600x2304 PNGs, seven megabytes each: a whole GFS fan decoded
    would be gigabytes. The page keeps a window around the hour on screen,
    biased the way it is travelling, and lets the rest go."""
    big = _state(hours=list(range(0, 385, 3)),
                 built={str(h): f"file:///fan/frame_{h:03d}.web.jpg" for h in range(0, 385, 3)},
                 skip=[])
    got = _run(page, """
      W.FB_SET(NEXT);
      flush();
      const s0 = S();
      for (let i = 0; i < 20; i++) E('stepNext').dispatch('click', {});
      flush();
      const s1 = S();
      console.log(JSON.stringify({win: s0.decodeWin, eff: s0.effectiveWin, n0: s0.decoded.length, hour1: s1.hour,
                                  n1: s1.decoded.length, lo1: Math.min(...s1.decoded),
                                  hi1: Math.max(...s1.decoded), built: s1.built.length}));
    """, tmp_path, next_state=big)
    assert got["built"] == 129
    assert got["eff"] == got["win"] == 30, "proxy frames get the full window"
    assert got["n0"] <= 2 * got["win"] + 2, "the whole fan was decoded at once"
    assert got["hour1"] == 60
    assert got["n1"] <= 2 * got["win"] + 2, "stepping leaked decoded frames behind it"
    assert got["hi1"] >= 60 + 3 * got["win"] - 3, "the window does not lead in the direction of travel"
    assert got["lo1"] >= 60 - 3 * got["win"], "frames far behind were kept"


def test_a_png_on_screen_shrinks_the_window_to_four(page, tmp_path):
    """Before the proxy lane has been through, the frames are the 7 MB
    PNGs. Ten of those either side is a third of a gigabyte of decodes for
    a fan somebody just clicked on; four is a page that still scrubs."""
    raw = _state(hours=list(range(0, 385, 3)),
                 built={str(h): f"file:///fan/frame_{h:03d}.png" for h in range(0, 385, 3)},
                 skip=[])
    got = _run(page, """
      W.FB_SET(NEXT);
      flush();
      const s = S();
      console.log(JSON.stringify({win: s.decodeWin, eff: s.effectiveWin, n: s.decoded.length}));
    """, tmp_path, next_state=raw)
    assert got["win"] == 30 and got["eff"] == 4
    assert got["n"] <= 2 * 4 + 2, "PNG frames were decoded ten deep"


def test_a_part_proxied_fan_decodes_its_pngs_four_deep_wherever_they_sit(page, tmp_path):
    """The proxy lane makes proxies oldest first, sixteen at a time. Once
    F000's had landed the window was decided by the proxy on screen, jumped
    to thirty, and the page decoded the thirty 33 MB PNGs around it — 0.95 GB,
    2.3 GB with the window at sixty. Each frame is judged by its own kind: the
    proxies get the window, the PNGs four hours of it, at any window."""
    mixed = _state(hours=list(range(0, 385, 3)),
                   built={str(h): (f"file:///fan/frame_{h:03d}.web.jpg" if h < 48
                                   else f"file:///fan/frame_{h:03d}.png")
                          for h in range(0, 385, 3)},
                   skip=[])
    got = _run(page, """
      const pngAsked = () => pending.filter(i => /\\.png$/.test(i.src)).length;
      W.FB_SET(NEXT);
      const asked0 = pngAsked();
      flush();
      const s0 = S();
      E('win-60').dispatch('click', {});
      const asked60 = pngAsked();
      flush();
      const s60 = S();
      for (let i = 0; i < 15; i++) E('stepNext').dispatch('click', {});   // F045, the last proxy
      flush();
      const s45 = S();
      console.log(JSON.stringify({asked0, asked60, png0: s0.decodedPng, n0: s0.decoded.length,
                                  png60: s60.decodedPng, n60: s60.decoded.length, eff: s0.effectiveWin,
                                  hour45: s45.hour, png45: s45.decodedPng, held45: s45.askedPng}));
    """, tmp_path, next_state=mixed)
    assert got["eff"] == 30, "the proxy on screen keeps its window"
    assert got["asked0"] <= 7 and got["png0"] <= 7, got
    assert got["n0"] >= 16, "the proxies around the hour were not decoded"
    assert got["asked60"] <= 7 and got["png60"] <= 7, got
    assert got["n60"] >= 16
    assert got["hour45"] == 45 and got["png45"] <= 7 and got["held45"] <= 7, got


def test_frames_are_owned_as_bitmaps_and_closed_when_they_leave_the_window(page, tmp_path):
    """Where the browser offers createImageBitmap the page decodes each frame
    ONCE into a bitmap it owns, lets the Image's encoded bytes go, and closes
    the bitmap when the frame leaves the decode window — so the window's
    bytes are exactly the window's frames and a draw never re-decodes."""
    big = _state(hours=list(range(0, 385, 3)),
                 built={str(h): f"file:///fan/frame_{h:03d}.web.jpg" for h in range(0, 385, 3)},
                 skip=[])
    got = _run(page, """
      const closed = [], made = [];
      global.createImageBitmap = im => { const url = im.src; made.push(url);
        return Promise.resolve({url, close() { closed.push(url); }}); };
      (async () => {
        W.FB_SET(NEXT);
        flush(); await hop();
        r.settle();
        const s0 = S();
        const draws = r.ops('cv').filter(o => o.op === 'drawImage').length;
        const released = pending.length;             // nothing re-asked
        for (let i = 0; i < 20; i++) E('stepNext').dispatch('click', {});
        flush(); await hop();
        const s1 = S();
        console.log(JSON.stringify({made: made.length, n0: s0.decoded.length, draws, released,
                                    closed: closed.length, n1: s1.decoded.length, hour1: s1.hour,
                                    early: closed.filter(u => /frame_000|frame_003/.test(u)).length}));
      })();
    """, tmp_path, next_state=big)
    assert got["made"] >= got["n0"] >= 1, "frames were not decoded into bitmaps"
    assert got["draws"] >= 1, "the bitmap never reached the canvas"
    assert got["closed"] >= 1 and got["early"] >= 1, \
        "frames that left the window kept their bitmaps"
    assert got["n1"] <= 2 * 30 + 2 and got["hour1"] == 60


# ---------------------------------------------------------------------------
# The Python half
# ---------------------------------------------------------------------------
def test_the_page_is_self_contained_and_themed(page):
    html = open(page, encoding="utf-8").read()
    assert "http://" not in html and "https://" not in html.replace("https://weather.cod.edu", "")
    assert ":root{--fb-bg:" in html, "the app's palette was not baked in"
    assert "__FB_" not in html, "an un-substituted template token survived the bake"
    assert 'id="stamp"' not in html, "the caption over the picture is gone; the readout is a tooltip"


def test_the_template_fingerprint_moves_with_the_template(tmp_path, monkeypatch):
    a = fb_model_web.template_sig()
    tpl = tmp_path / "t.html"
    tpl.write_text(open(fb_model_web.TEMPLATE, encoding="utf-8").read() + "\n<!-- x -->",
                   encoding="utf-8")
    monkeypatch.setattr(fb_model_web, "TEMPLATE", str(tpl))
    assert fb_model_web.template_sig() != a


def test_proxies_are_light_and_a_stale_one_does_not_count(tmp_path):
    from PIL import Image
    png = tmp_path / "frame_000.png"
    Image.new("RGBA", (3600, 2304), (32, 38, 47, 255)).save(png)
    assert not fb_model_web.has_proxy(str(png))
    assert fb_model_web.frame_url(str(png)).endswith("frame_000.png")
    made = fb_model_web.make_proxies([str(png)])
    assert made == [str(tmp_path / "frame_000.web.jpg")]
    with Image.open(made[0]) as im:
        assert im.width == fb_model_web.PROXY_WIDTH and im.mode == "RGB"
    assert os.path.getsize(made[0]) < os.path.getsize(png)
    assert fb_model_web.has_proxy(str(png))
    assert fb_model_web.frame_url(str(png)).endswith("frame_000.web.jpg")
    # the rota re-cuts the hour: the old proxy is the wrong chart now
    os.utime(png, None)
    os.utime(made[0], (1, 1))
    assert not fb_model_web.has_proxy(str(png))
    assert fb_model_web.frame_url(str(png)).endswith(".png")
    assert fb_model_web.png_size(str(png)) == (3600, 2304)


def test_a_frame_url_survives_a_hash_a_question_mark_and_a_space(tmp_path):
    """The page draws file:// URLs, and a URL is not a path: glued together
    as "file://" + path, a cache under ~/Documents/C#/ turned everything
    after the '#' into a fragment and every frame of every fan failed to
    load. The URL is percent-encoded and still names the same file."""
    from urllib.parse import unquote, urlsplit
    from PIL import Image
    d = tmp_path / "My #1 Charts?" / "100% sure"
    d.mkdir(parents=True)
    png = d / "frame_000.png"
    Image.new("RGB", (40, 30), (1, 2, 3)).save(png)
    def check(want):
        url = fb_model_web.frame_url(str(png))
        parts = urlsplit(url)
        assert parts.scheme == "file" and not parts.fragment and not parts.query, url
        assert unquote(parts.path) == os.path.abspath(want) or \
            unquote(parts.path).lstrip("/") == os.path.abspath(want).replace("\\", "/"), url
        assert " " not in url and "#" not in url and "?" not in url
    check(str(png))                                 # the PNG, before its proxy
    check(fb_model_web.make_proxies([str(png)])[0])  # ...and the proxy after


def test_the_proxy_lane_is_a_command(tmp_path, capsys):
    from PIL import Image
    pngs = []
    for i in range(2):
        p = tmp_path / f"frame_{i:03d}.png"
        Image.new("RGB", (200, 120), (10 * i, 0, 0)).save(p)
        pngs.append(str(p))
    assert fb_model_web.main(["--proxy"] + pngs) == 0
    out = capsys.readouterr().out.splitlines()
    assert sum(1 for ln in out if ln.startswith("PROXY ")) == 2
    assert out[-1] == "PROXY_DONE 2"
    assert fb_model_web.main([]) == 2


def test_a_proxy_lane_that_could_not_make_every_proxy_says_so(tmp_path, capsys):
    """The host retries a batch only when the lane exits nonzero, and the lane
    exited 0 whenever its arguments parsed — so a frame it could not read
    that moment was never asked for again and stayed a full PNG. The good
    frames beside it still get theirs."""
    from PIL import Image
    good = tmp_path / "frame_000.png"
    Image.new("RGB", (200, 120), (10, 0, 0)).save(good)
    bad = tmp_path / "frame_001.png"
    bad.write_bytes(good.read_bytes()[:60])                 # truncated
    assert fb_model_web.main(["--proxy", str(bad), str(good)]) == 1
    assert fb_model_web.has_proxy(str(good)) and not fb_model_web.has_proxy(str(bad))
    assert capsys.readouterr().out.splitlines()[-1] == "PROXY_DONE 1"
    # ...and a batch whose frames all have proxies already is a done job
    bad.write_bytes(good.read_bytes())
    assert fb_model_web.main(["--proxy", str(bad), str(good)]) == 0


def test_geo_reads_the_native_size_beside_the_box(tmp_path):
    from PIL import Image
    d = tmp_path / "forecast_maps" / "20260916"
    anim = d / "anim_fcst_gfs_mslp_20260916120000"
    anim.mkdir(parents=True)
    Image.new("RGB", (360, 230), (0, 0, 0)).save(anim / "frame_000.png")
    (d / "fcst_gfs_mslp_20260916_f000.png.geo.json").write_text(
        json.dumps({"axes_px": [10, 5, 350, 225], "extent": [-130, -60, 20, 55]}))
    g = fb_model_web.geo(str(anim / "frame_000.png"))
    assert g["axes_px"] == [10, 5, 350, 225] and g["native"] == [360, 230]
    assert re.match(r"^:root\{--fb-bg:#[0-9A-Fa-f]{6};", fb_model_web.theme_css())


CONUS_BOX = [-125.0, -66.5, 20.0, 50.0]
NW_BOX = [-129.0, -100.75, 36.75, 52.0]


def _chart(folder, name, extent, size=(36, 23)):
    """A chart and its sidecar the way the engine leaves them in a stage dir."""
    from PIL import Image
    folder.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, (0, 0, 0)).save(folder / name)
    (folder / (name + ".geo.json")).write_text(json.dumps(
        {"image_w": size[0], "image_h": size[1], "axes_px": [1, 1, 30, 20],
         "extent": extent, "proj": "platecarree"}))
    return folder / name


def test_a_fan_frame_carries_its_own_sidecar_and_run(tmp_path):
    """Pinned to the engine's REAL names. The card's default product is 500 mb
    vorticity: its anim folder is named for the command (vort500) and its
    charts for the tag and level (fcst_gfs_vorticity_f006_500mb_...Z), so a
    prefix match one directory out found nothing — no readout, no cycle. The
    frame's own copy of its sidecar answers both, stamped with the run."""
    day = tmp_path / "forecast_maps" / "20260916"
    anim = day / "anim_fcst_gfs_vort500_20260916193000"
    src = _chart(anim / ".stage-000", "fcst_gfs_vorticity_f006_500mb_20260916_1800Z.png",
                 CONUS_BOX)
    anim.mkdir(exist_ok=True)
    frame = anim / "frame_000.png"
    os.replace(src, frame)
    assert fb_model_web.geo(str(frame)) is None, "precondition: nothing ties the still's name to it"
    side = fb_model_web.adopt_sidecar(str(src), str(frame), "2026091612")
    assert side == str(frame) + ".geo.json"
    assert os.path.exists(str(src) + ".geo.json"), "the still's sidecar must stay where it landed"
    g = fb_model_web.geo(str(frame))
    assert g["extent"] == CONUS_BOX and g["native"] == [36, 23]
    assert fb_model_web.run_stamp(str(frame)) == "2026091612"
    # a chart that wrote no sidecar gives the frame none, and a bad run is not stamped
    assert fb_model_web.adopt_sidecar(str(tmp_path / "nomap.png"), str(frame)) is None
    fb_model_web.adopt_sidecar(str(src), str(frame), "latest")
    assert fb_model_web.run_stamp(str(frame)) == ""


def test_a_sector_fan_never_borrows_the_full_conus_sidecar(tmp_path):
    """The anim folder carries no sector; a sector's sidecars are named
    nw_fcst_.... With the CONUS lap of the same product in the day folder, an
    NW frame without a sidecar of its own was answered with the CONUS box, and
    the readout at the middle of the NW chart said 31.70N 96.61W. It gets its
    own box when it has one, and no answer rather than the wrong one."""
    day = tmp_path / "forecast_maps" / "20260916"
    _chart(day, "fcst_gfs_mslp_temp_f000_20260916_1200.png", CONUS_BOX)
    _chart(day, "nw_fcst_gfs_mslp_temp_f000_20260916_1200.png", NW_BOX)
    anim = day / "anim_fcst_gfs_mslp_20260916131500"
    frame = _chart(anim, "frame_000.png", NW_BOX)
    os.remove(str(frame) + ".geo.json")
    assert fb_model_web.geo(str(frame)) is None, \
        "a sector fan was answered with another region's projection"
    nw_src = day / "nw_fcst_gfs_mslp_temp_f000_20260916_1200.png"
    fb_model_web.adopt_sidecar(str(nw_src), str(frame), "2026091612")
    assert fb_model_web.geo(str(frame))["extent"] == NW_BOX
    # A day folder holding one region's laps only still answers an old frame.
    solo = tmp_path / "solo" / "20260916"
    _chart(solo, "fcst_gfs_mslp_temp_f003_20260916_1500.png", CONUS_BOX)
    old = _chart(solo / "anim_fcst_gfs_mslp_20260916120000", "frame_000.png", CONUS_BOX)
    os.remove(str(old) + ".geo.json")
    assert fb_model_web.geo(str(old))["extent"] == CONUS_BOX


def test_the_run_stamp_never_names_another_laps_cycle(tmp_path):
    """Every lap files its sidecars into the same local-day folder, and the
    first name that sorts is the lowest hour of the day's OLDEST cycle: the
    header read '09/16/2026 00Z GFS' over 12Z frames. A frame says its own
    run or nothing."""
    day = tmp_path / "forecast_maps" / "20260916"
    for valid in ("20260916_0000", "20260916_0600", "20260916_1200"):
        _chart(day, f"fcst_gfs_mslp_temp_f000_{valid}.png", CONUS_BOX)
    anim = day / "anim_fcst_gfs_mslp_20260916131500"
    frame = _chart(anim, "frame_000.png", CONUS_BOX)
    os.remove(str(frame) + ".geo.json")
    assert fb_model_web.run_stamp(str(frame)) == "", "a lap's cycle was guessed off a neighbor"
    fb_model_web.adopt_sidecar(str(day / "fcst_gfs_mslp_temp_f000_20260916_1200.png"),
                               str(frame), "2026091612")
    assert fb_model_web.run_stamp(str(frame)) == "2026091612"
    assert fb_model_web.run_stamp(str(tmp_path / "nowhere" / "frame_000.png")) == ""


# ---------------------------------------------------------------------------
# A second host: the Tropical Models page (fb_tropmodels) is THIS page with
# its furniture renamed by the state.
# ---------------------------------------------------------------------------
def test_a_host_may_rename_the_furniture_and_the_charts_page_is_untouched(page, tmp_path):
    st = _state(map=False, light_png=True,
                labels={"brand": "Tropical Models", "region": "Storm",
                        "quiet": "On demand · broadcast version",
                        "genhour": "On demand: a file on the Preview tab."},
                built={str(h): f"file:///tm/f{h:03d}.png" for h in (0, 6, 12, 18)})
    got = _run(page, """
      const before = {brand: r.el('brandKind').textContent, region: r.el('regionLabel').textContent,
                      map: r.el('mapToggle').style.display};
      W.FB_SET(NEXT);
      flush(); r.settle();
      const after = {brand: r.el('brandKind').textContent, region: r.el('regionLabel').textContent,
                     map: r.el('mapToggle').style.display,
                     tip: r.el('genhour').title, decoded: S().decoded,
                     cap: r.el('gensCap').textContent,
                     quiet: r.el('gens').classList.contains('quiet')};
      console.log(JSON.stringify({before, after}));
    """, tmp_path, next_state=st)
    assert got["before"] == {"brand": "Forecast", "region": "Region", "map": ""}
    a = got["after"]
    assert a["brand"] == "Tropical Models" and a["region"] == "Storm"
    assert a["map"] == "none"
    assert a["tip"].startswith("On demand")
    assert a["quiet"] and a["cap"] == "On demand · broadcast version"
    assert a["decoded"] == [0, 6, 12, 18], "light PNGs get the whole decode window"


# ---------------------------------------------------------------------------
# A sub-hourly fan: the numbers are MINUTES, and only the words change
# ---------------------------------------------------------------------------
def test_a_minute_fan_is_named_by_the_clock_and_steps_like_any_other(page, tmp_path):
    """The HRRR's 15-minute charts (S.unit === "min"). The frame numbers stay
    integers, so the grid ids, the built map and the stepping are untouched;
    the rail, the cells and the sentences read +H:MM instead of Fxxx."""
    mins = list(range(15, 181, 15))
    st = _state(key="fan:forecast_maps.py refc15 --model hrrr --fhr-unit min",
                unit="min", model="HRRR", hours=mins, skip=[], step="15",
                built={str(m): f"file:///fan/frame_{i:03d}.web.jpg"
                       for i, m in enumerate(mins[:6])},
                window=[0, 3], max_hour=18)
    got = _run(page, """
      W.FB_SET(NEXT); flush();
      E('fh75').dispatch('click', {});
      const a = S();
      W.FB_STEP(1);
      const b = S();
      console.log(JSON.stringify({
        cell15: E('fh15').textContent, cell75: E('fh75').textContent,
        cell120: E('fh120').textContent, tip120: E('fh120').title,
        hourA: a.hour, hourB: b.hour, handle: r.el('slider').textContent,
        gen: r.el('genhour').textContent, count: r.el('hourcount').textContent,
        ev: events().filter(e => e.kind === 'hour').map(e => e.value)}));
    """, tmp_path, next_state=st)
    assert got["cell15"] == "0:15" and got["cell75"] == "1:15"
    assert got["cell120"] == "2:00"
    assert got["tip120"].startswith("+2:00"), got["tip120"]
    assert got["hourA"] == 75 and got["hourB"] == 90, "a step is the next FRAME"
    assert got["handle"] == "1:30"
    assert got["gen"] == "Generate +1:30 as a file"
    assert got["count"] == "6 of 12 frames built · filling in"
    assert got["ev"][-1] == 90, "Qt hears the frame's own number, in minutes"


# ---------------------------------------------------------------------------
# Generate the loop + MP4 — the reader's frames, at the reader's frame rate
# ---------------------------------------------------------------------------
def test_the_loop_maker_opens_on_the_whole_fan(page, tmp_path):
    """The button used to fire a loop of the whole window at the card's rate.
    It opens the maker now, and the maker STARTS there: every frame of the
    fan on screen, every one of them, at the card's frames per second. The
    hour the model does not post is not offered as an end — an animation
    whose last frame the engine will never draw is not a thing to offer."""
    got = _run(page, """
      events();
      r.el('genloop').dispatch('click', {});
      const opts = sel => r.el(sel).children.map(o => o.textContent);
      console.log(JSON.stringify({
        open: r.el('loopmk').classList.contains('show'),
        from: opts('loopfrom'), lo: r.el('loopfrom').value, hi: r.el('loopto').value,
        every: opts('loopevery'), mult: r.el('loopevery').value,
        fps: r.el('loopfps').value, hint: r.el('loopHint').textContent,
        ev: events()}));
    """, tmp_path)
    assert got["open"] is True
    assert got["ev"] == [], "opening the maker must not ask for anything"
    assert got["from"] == ["F000", "F006", "F012", "F018", "F024", "F030", "F036", "F042"], \
        "F048 is not posted by this model and must not be offered as an end"
    assert (got["lo"], got["hi"]) == ("0", "42")
    assert got["every"][:3] == ["every 6 h", "every 12 h", "every 18 h"]
    assert got["mult"] == "1" and got["fps"] == "8"
    assert got["hint"] == "8 frames · F000 to F042 · every 6 h · 1 s at 8 fps"


def test_the_loop_maker_asks_for_the_frames_and_the_rate_it_was_given(page, tmp_path):
    got = _run(page, """
      events();
      r.el('genloop').dispatch('click', {});
      r.el('loopfrom').value = '12'; r.el('loopfrom').dispatch('change', {});
      r.el('loopto').value = '36'; r.el('loopto').dispatch('change', {});
      r.el('loopevery').value = '2'; r.el('loopevery').dispatch('change', {});
      r.el('loopfps').value = '3'; r.el('loopfps').dispatch('change', {});
      const hint = r.el('loopHint').textContent;
      r.el('loopmake').dispatch('click', {});
      console.log(JSON.stringify({hint, ev: events(), shut: r.el('loopmk').classList.contains('show'),
                                  said: r.el('status').textContent}));
    """, tmp_path)
    assert got["hint"] == "3 frames · F012 to F036 · every 12 h · 1 s at 3 fps"
    assert got["ev"] == [{"kind": "generate", "what": "fan", "lo": 12, "hi": 36,
                          "step": 12, "fps": 3, "look": "minimal"}]
    assert got["shut"] is False, "the maker closes on the ask"
    assert "3 fps" in got["said"]


def test_the_loop_maker_asks_for_the_look_it_was_given(page, tmp_path):
    """Broadcast, Minimal, or Both: the MP4's look is the loop's own pick,
    starting on the Saved look (Minimal here, the page having said none)."""
    got = _run(page, """
      events();
      r.el('genloop').dispatch('click', {});
      const on = () => r.el('loopLook').children.filter(b => b.className === 'on')
                        .map(b => b.textContent);
      const start = on();
      const labels = r.el('loopLook').children.map(b => b.textContent);
      r.el('loopLook').children[2].dispatch('click', {});
      const after = on(), hint = r.el('loopHint').textContent;
      r.el('loopmake').dispatch('click', {});
      console.log(JSON.stringify({start, labels, after, hint, ev: events()}));
    """, tmp_path)
    assert got["labels"] == ["Broadcast", "Minimal", "Both"]
    assert got["start"] == ["Minimal"]
    assert got["after"] == ["Both"]
    assert "two MP4s" in got["hint"]
    assert got["ev"][-1]["look"] == "both"


def test_the_frame_rate_is_a_box_you_type_a_number_into(page, tmp_path):
    """Any whole number of frames a second, one to ten. Nothing above the cap,
    nothing at or below zero, and nothing at all is the rate it opened on —
    an empty box is someone mid-thought, not an error to shout about."""
    got = _run(page, """
      events();
      r.el('genloop').dispatch('click', {});
      const typeFps = v => { r.el('loopfps').value = v; r.el('loopfps').dispatch('change', {}); };
      const read = () => ({fps: r.el('loopfps').value, hint: r.el('loopHint').textContent});
      typeFps('2');   const two = read();
      typeFps('200'); const over = read();
      typeFps('0');   const zero = read();
      typeFps('-4');  const neg = read();
      typeFps('');    const empty = read();
      console.log(JSON.stringify({two, over, zero, neg, empty,
                                  presets: !W.FB_EL('loopfpsOpts'), ev: events()}));
    """, tmp_path)
    assert got["presets"] is True, "the rate is a box now, not a ladder of buttons"
    assert got["two"]["fps"] == "2" and "4 s at 2 fps" in got["two"]["hint"]
    assert got["over"]["fps"] == "10", "a rate past the cap was taken as typed"
    assert got["zero"]["fps"] == "10" and got["neg"]["fps"] == "10", \
        "zero or a negative rate is not a frame rate"
    assert got["empty"]["fps"] == "10", "an empty box threw away the rate"
    assert got["ev"] == [], "typing a rate is not asking for a loop"


def test_a_loop_of_one_frame_is_refused(page, tmp_path):
    got = _run(page, """
      events();
      r.el('genloop').dispatch('click', {});
      r.el('loopfrom').value = '18'; r.el('loopfrom').dispatch('change', {});
      r.el('loopto').value = '18'; r.el('loopto').dispatch('change', {});
      const one = {hint: r.el('loopHint').textContent, off: !!r.el('loopmake').disabled};
      r.el('loopmake').dispatch('click', {});
      console.log(JSON.stringify({one, ev: events()}));
    """, tmp_path)
    assert got["one"]["off"] is True and "at least two frames" in got["one"]["hint"]
    assert got["ev"] == [], "a loop of one frame must not be asked for"


def test_the_loop_maker_counts_the_quarter_hours_of_a_subhourly_fan(page, tmp_path):
    """A sub-hourly HRRR fan's frames are MINUTES (the card's step combo still
    counts hours), so the cadences it offers are the quarter hour and its
    multiples, and the labels are the page's own +h:mm."""
    st = _state(unit="min", fan_step=15, step="6", fps="12",
                hours=list(range(15, 121, 15)), skip=[],
                built={str(h): f"file:///fan/f_{h}.web.jpg" for h in range(15, 121, 15)},
                key="fan:hrrr15")
    got = _run(page, """
      W.FB_SET(NEXT);
      r.el('genloop').dispatch('click', {});
      const opts = sel => r.el(sel).children.map(o => o.textContent);
      r.el('loopevery').value = '4'; r.el('loopevery').dispatch('change', {});
      const hint = r.el('loopHint').textContent;
      r.el('loopmake').dispatch('click', {});
      console.log(JSON.stringify({from: opts('loopfrom').slice(0, 3), every: opts('loopevery').slice(0, 4),
                                  fps: r.el('loopfps').value, hint, ev: events()}));
    """, tmp_path, next_state=st)
    assert got["from"] == ["+0:15", "+0:30", "+0:45"]
    assert got["every"] == ["every 15 min", "every 30 min", "every 45 min", "every 1 h"]
    assert got["fps"] == "10", "the card's 12 fps is past the cap the box takes"
    assert got["hint"] == "2 frames · +0:15 to +1:15 · every 1 h · 0.2 s at 10 fps"
    assert got["ev"] == [{"kind": "generate", "what": "fan", "lo": 15, "hi": 75,
                          "step": 60, "fps": 10, "look": "minimal"}], \
        "a sub-hourly loop counts in minutes, as its frame numbers do"


def test_the_loop_maker_has_nothing_to_offer_before_a_fan_exists(page, tmp_path):
    """A region and product the card cannot make a fan for: the page says
    why, and the maker opens onto no frames rather than throwing."""
    st = _state(hours=[], built={}, skip=[], why="Pick a model that posts this.")
    got = _run(page, """
      W.FB_SET(NEXT);
      r.el('genloop').dispatch('click', {});
      r.el('loopmake').dispatch('click', {});
      console.log(JSON.stringify({hint: r.el('loopHint').textContent,
                                  off: !!r.el('loopmake').disabled, ev: events()}));
    """, tmp_path, next_state=st)
    assert got["off"] is True and "at least two frames" in got["hint"]
    assert [e for e in got["ev"] if e["kind"] == "generate"] == []


# ---------------------------------------------------------------------------
# 2026-09-28: the model strip in its groups, and the four icons saying what
# they are when the matte beside the chart has room
# ---------------------------------------------------------------------------
def test_the_models_stand_in_their_groups(page, tmp_path):
    got = _run(page, """
      const qm = r.el('quickmod');
      const clusters = qm.children.map(c => ({
        cls: c.className,
        cap: c.children[0].textContent,
        chips: c.children.slice(1).map(b => b.id)}));
      console.log(JSON.stringify({clusters, hrrr: !!E('qm-HRRR')}));
    """, tmp_path)
    assert got["clusters"] == [
        {"cls": "qmg", "cap": "Short Range", "chips": ["qm-HRRR"]},
        {"cls": "qmg", "cap": "Long Range", "chips": ["qm-GFS"]}], got
    assert got["hrrr"], "a chip lost the id the page and its tests find it by"


def test_the_icons_say_what_they_are_where_there_is_room(page, tmp_path):
    got = _run(page, """
      flush(); r.settle();
      const labeled = () => ['mapToggle', 'settingsToggle', 'helpToggle', 'saveToggle']
          .map(id => r.el(id).classList.contains('labeled'));
      const narrow = labeled();              // the chart fills the stub's pane
      r.el('stage').box = {x: 0, y: 0, width: 1800, height: 500};
      r.el('cv').box = {x: 0, y: 0, width: 1800, height: 500};
      r.fire('resize', {}); r.settle();
      const wide = labeled();                // a wide, short pane: matte to spare
      console.log(JSON.stringify({narrow, wide}));
    """, tmp_path)
    assert got["narrow"] == [False] * 4, "words laid over the chart itself"
    assert got["wide"] == [True] * 4, "the icons stayed bare circles beside empty matte"


def test_the_rail_drops_a_model_list_the_model_strip_already_says(page, tmp_path):
    """2026-09-28: "Simulated Reflectivity (HRR…" -- the rail cut its rows off
    on a parenthesis naming the models, which the strip above says lit or dim."""
    cat = [{"group": "Precip & Clouds",
            "items": ["Simulated Reflectivity (HRRR/NAM3k)", "Surface Forecast (MSLP)",
                      "Dust Optical Depth (NASA GEOS)", "Near-Surface Smoke (HRRR)",
                      "Echo Chart (HRRR)", "Echo Chart (RRFS)"]},
           {"group": "Wind Shear", "items": ["Sfc-6 km Bulk Shear"]}]
    got = _run(page, """
      const row = l => E('prod-' + l.replace(/[^A-Za-z0-9]+/g, '_'));
      const read = () => NEXT.catalog[0].items.map(l => [row(l).textContent, row(l).title]);
      W.FB_SET(NEXT);
      const fcst = read(), shear = E('grp-Wind_Shear').textContent;
      W.FB_SET(Object.assign({}, NEXT, {mode: 'Analysis'}));
      console.log(JSON.stringify({fcst, shear, ana: read().map(x => x[0])}));
    """, tmp_path, next_state=_state(catalog=cat, group="Precip & Clouds",
                                     product="Surface Forecast (MSLP)"))
    names = [t for t, _tip in got["fcst"]]
    assert names == ["Simulated Reflectivity", "Surface Forecast (MSLP)",
                     "Dust Optical Depth (NASA GEOS)", "Near-Surface Smoke",
                     "Echo Chart (HRRR)", "Echo Chart (RRFS)"], names
    assert [tip for _t, tip in got["fcst"]] == cat[0]["items"], "the full name left the tooltip"
    assert got["shear"] == "Shear"
    assert got["ana"] == cat[0]["items"], "the Analysis side has no model strip to say it"


def test_a_frame_of_another_size_is_fit_at_its_own(page, tmp_path):
    """Evan, 2026-09-28: "this chart looks warped" -- a 1.46:1 map on screen at
    1.2:1. The page learned a frame's size once per key and drew every later
    frame into that box, so a chart re-rendered at another size under the
    same key (a taller legend band; the pane look's key moved to the side)
    was stretched."""
    got = _run(page, """
      const resize = () => pending.forEach(i => {
        if (/frame_006/.test(i.src)) { i.naturalWidth = i.width = 1734; i.naturalHeight = i.height = 1145; }
      });
      resize(); flush(); r.settle();
      const a = [S().natW, S().natH, S().hour];
      E('fh6').dispatch('click', {}); r.settle();
      resize(); flush(); r.settle();
      const b = [S().natW, S().natH, S().hour];
      E('fh0').dispatch('click', {}); r.settle(); flush(); r.settle();
      const c = [S().natW, S().natH, S().hour];
      console.log(JSON.stringify({a, b, c}));
    """, tmp_path)
    assert got["a"] == [1600, 1024, 0]
    assert got["b"] == [1734, 1145, 6], "the new frame was drawn into the old one's box"
    assert got["c"] == [1600, 1024, 0]
