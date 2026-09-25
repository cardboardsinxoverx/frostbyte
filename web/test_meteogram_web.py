"""Interactive meteogram / plume export: the payload has to survive a real
ensemble, and the drawing has to land inside the plot box.

THE BUGS THESE PIN.

1. A member that never posted is an all-NaN row. It draws nothing, pads the
   payload, and — the part that actually bites — shifts the member LABELS if
   the rows are dropped without dropping the names in step, so isolating
   "member 12" in the viewer reports member 9's name.

2. A gap in a series is a gap, not a zero. The control member drops out for a
   couple of steps often enough (a cycle that posted late), and a line drawn
   straight through the hole is a forecast the model never made.

3. The first draw happens before the flex layout has settled. Measured once at
   962x613 in the pane against a canvas sized 1x340: the whole product rendered
   into a one-pixel column, with no window resize ever following to correct it.
   That is invisible in a screenshot diff and obvious in the canvas size.

4. Percentile envelopes drawn by the figure and printed by the viewer have to
   be the same numbers. They come from one function now (plume_stats); this
   pins that they still agree.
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

import fb_meteogram_web as W
import fb_web_assets

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


# ---------------------------------------------------------------------------
# Payload
# ---------------------------------------------------------------------------
def _times(n=12):
    import datetime
    t0 = datetime.datetime(2026, 8, 15, 12, tzinfo=datetime.timezone.utc)
    return [t0 + datetime.timedelta(hours=6 * i) for i in range(n)]


def _panel(**over):
    n = 12
    kw = dict(key="t", label="Temperature (°F)", unit="°F", color="#ff7043",
              digits=1,
              series_=[W.series("mean", "Ensemble mean",
                                [70.0 + i for i in range(n)], "#ff7043", 2.8)])
    kw.update(over)
    return W.panel(**kw)


def test_naive_times_are_read_as_utc():
    """Every product feeding this builds its axis off a model cycle, which is
    UTC by construction. Guessing local time would slide a plume by the box's
    offset — silently, and only for users not on UTC."""
    import datetime
    naive = datetime.datetime(2026, 8, 15, 12)
    aware = datetime.datetime(2026, 8, 15, 12, tzinfo=datetime.timezone.utc)
    assert W.to_epoch_ms([naive]) == W.to_epoch_ms([aware])


def test_nan_never_reaches_the_json():
    """A NaN anywhere — data, metadata, an envelope edge — becomes null."""
    n = 12
    vals = [70.0 + i for i in range(n)]
    vals[3] = float("nan")
    lo = [60.0] * n
    hi = [80.0] * n
    hi[5] = float("nan")
    pay = W.build_payload(
        meta={"title": "x", "lat": float("nan"), "lon": -84.6},
        times=_times(n),
        panels=[_panel(
            series_=[W.series("mean", "Mean", vals, "#fff", 2.0)],
            bands=[W.band("p", "10–90%", lo, hi, "#fff", 0.2)],
            members_=W.members(["a", "b"], [vals, [np.float64("nan")] * n]))])

    blob = json.dumps(pay, allow_nan=False)          # must not raise
    assert "NaN" not in blob and "Infinity" not in blob
    assert pay["meta"]["lat"] is None and pay["meta"]["lon"] == -84.6
    assert pay["panels"][0]["series"][0]["values"][3] is None
    assert pay["panels"][0]["bands"][0]["hi"][5] is None


def test_dead_members_drop_and_take_their_labels_with_them():
    """Bug 1. A member that never posted is an all-NaN row; dropping the rows
    without dropping the names renames every member after it."""
    n = 8
    good = [50.0 + i for i in range(n)]
    dead = [float("nan")] * n
    pay = W.build_payload(
        meta={}, times=_times(n),
        panels=[_panel(members_=W.members(
            ["gec00", "gep01", "gep02", "gep03"],
            [good, dead, good, good]))])

    m = pay["panels"][0]["members"]
    assert len(m["values"]) == 3
    assert m["labels"] == ["gec00", "gep02", "gep03"]     # gep01 gone, not renamed


def test_a_step_with_no_time_drops_out_of_every_column_together():
    """The viewer indexes every series positionally against `times`. A step
    that cannot be placed has to leave every column at once or the whole panel
    is off by one from that point on."""
    n = 6
    t = _times(n)
    t[2] = None
    vals = [float(i) for i in range(n)]
    pay = W.build_payload(
        meta={}, times=t,
        panels=[_panel(series_=[W.series("m", "M", vals, "#fff", 2.0)],
                       bands=[W.band("b", "B", vals, vals, "#fff", 0.2)],
                       members_=W.members(["a"], [vals]))])

    assert len(pay["times"]) == n - 1
    p = pay["panels"][0]
    assert p["series"][0]["values"] == [0.0, 1.0, 3.0, 4.0, 5.0]
    assert p["bands"][0]["lo"] == [0.0, 1.0, 3.0, 4.0, 5.0]
    assert p["members"]["values"][0] == [0.0, 1.0, 3.0, 4.0, 5.0]


def test_write_viewer_bakes_a_self_contained_page(tmp_path):
    """No sidecar JSON, no stylesheet next to it, no CDN — the file has to draw
    off a thumb drive on a box with no route out."""
    pay = W.build_payload(meta={"title": "KATL"}, times=_times(), panels=[_panel()])
    out = W.write_viewer(pay, str(tmp_path / "m.html"))
    html = open(out, encoding="utf-8").read()

    assert W.PLACEHOLDER not in html
    assert fb_web_assets.CORE_CSS_TOKEN not in html
    assert fb_web_assets.CORE_JS_TOKEN not in html
    assert "http://" not in html and "https://" not in html.replace("http://www.w3.org", "")
    back = json.loads(re.search(
        r'<script id="fb-meteogram" type="application/json">(.*?)</script>',
        html, re.S).group(1))
    assert back["meta"]["title"] == "KATL"


def test_a_script_tag_in_the_payload_cannot_break_out(tmp_path):
    """Station and storm text is not ours to trust; a closing script tag inside
    the JSON would end the block early and leave the rest as markup."""
    pay = W.build_payload(meta={"title": "</script><b>x</b>"},
                          times=_times(), panels=[_panel()])
    out = W.write_viewer(pay, str(tmp_path / "m.html"))
    html = open(out, encoding="utf-8").read()
    back = json.loads(re.search(
        r'<script id="fb-meteogram" type="application/json">(.*?)</script>',
        html, re.S).group(1))
    assert back["meta"]["title"] == "</script><b>x</b>"


# ---------------------------------------------------------------------------
# The emitted page, run under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _run_headless(html_path, script, width=1200, height=760):
    """Execute `script` against gui_web/fb_headless.js with the page loaded as
    `r`. Returns whatever the script prints as JSON."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = f"""
    const H = require({json.dumps(HEADLESS)});
    const fs = require('fs');
    const r = H.run(fs.readFileSync({json.dumps(str(html_path))}, 'utf8'),
                    {{width: {width}, height: {height}}});
    function pass() {{
      const o = r.canvas('bg').ops;
      const s = o.map((x, i) => x.op === 'clearRect' ? i : -1).filter(i => i >= 0);
      return o.slice(s[s.length - 1]);
    }}
    {script}
    """
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=120)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """A plume-shaped page: members, envelopes, a named control with a real gap."""
    n = 24
    rng = np.random.default_rng(4)
    data = 70 + rng.normal(0, 3, (12, n)).cumsum(axis=1) / 6
    ctrl = list(data[0])
    ctrl[9] = None                       # the late-posting cycle
    ctrl[10] = None
    lo = np.percentile(data, 10, axis=0)
    hi = np.percentile(data, 90, axis=0)
    pan = W.panel(
        "t", "Temperature (°F)", unit="°F", color="#ff7043", digits=1,
        series_=[W.series("mean", "Ensemble mean", data.mean(axis=0), "#ff7043", 2.8),
                 W.series("ctrl", "Control", ctrl, "#ffffff", 1.1, dash=[5, 2])],
        members_=W.members([f"gep{i:02d}" for i in range(12)], data, "#ff7043"),
        bands=[W.band("p1090", "10–90%", lo, hi, "#ff7043", 0.14)])
    pay = W.build_payload(meta={"title": "Plume", "slug": "p"},
                          times=_times(n), panels=[pan, _panel(key="d", label="Dewpoint (°F)")])
    out = tmp_path_factory.mktemp("web") / "plume.html"
    return W.write_viewer(pay, str(out))


@pytest.fixture(scope="module")
def page_compass(tmp_path_factory):
    """An observed-meteogram shape: a circular direction panel on a pinned
    compass ladder, and type-colored precipitation bars. No members, no bands —
    which is also what makes the toolbar assertions meaningful."""
    n = 8
    d = [350.0, 10.0, 20.0, 5.0, 355.0, 340.0, 15.0, 30.0]
    amt = [0.0, 0.06, 0.35, 0.0, 0.41, 0.44, 0.0, 0.0]
    cols = ["gray", "#6BCB77", "#6BCB77", "gray", "#4D96FF", "#6BCB77", "gray", "gray"]
    pay = W.build_payload(
        meta={"title": "KRMG", "slug": "k"}, times=_times(n),
        panels=[
            W.panel("wdir", "Wind direction", unit="°", color="#FFD700",
                    yticks=[(0, "N"), (90, "E"), (180, "S"), (270, "W"), (360, "N")],
                    series_=[W.series("dir", "Direction", d, "#FFD700", 1.6,
                                      mode="dots")]),
            W.panel("precip", "Precipitation (in)", unit="in", color="#6BCB77",
                    digits=2, floor=0,
                    series_=[W.series("precip", "Hourly precipitation", amt,
                                      "#6BCB77", 2.0, mode="bars",
                                      point_colors=cols)])])
    out = tmp_path_factory.mktemp("web") / "compass.html"
    return W.write_viewer(pay, str(out))


def test_a_control_for_something_absent_is_not_shown(page_compass):
    """An observed METAR meteogram has no ensemble members and no spread. A
    lit-up 'Members' button that does nothing when clicked is worse than no
    button — this page must hide it and keep the ones that still apply."""
    got = _run_headless(page_compass, """
      const vis = {};
      ['members','bands','lines','points'].forEach(k => {
        const b = r.doc.querySelector('[data-layer="' + k + '"]');
        vis[k] = b.style.display === 'none' ? 'hidden' : 'shown';
      });
      console.log(JSON.stringify(vis));
    """)
    assert got["members"] == "hidden"
    assert got["bands"] == "hidden"      # no envelopes on an observed trace
    assert got["lines"] == "shown"


def test_canvas_is_sized_to_the_pane_not_to_a_one_pixel_column(page):
    """Bug 3. The observer has to deliver a draw once the pane HAS a box."""
    got = _run_headless(page, "console.log(JSON.stringify(r.canvas('bg').size));")
    assert got == [1200, 760]


def test_everything_drawn_lands_inside_the_plot_box(page):
    """The transform is the whole product. A trace outside the frame means the
    axis mapping is wrong, and on a canvas that reads as 'the data looks odd'
    rather than as a bug."""
    got = _run_headless(page, """
      const p = pass();
      let b = {x0: 1e9, x1: -1e9, y0: 1e9, y1: -1e9};
      p.forEach(o => { if (o.op === 'lineTo' || o.op === 'moveTo') {
        b.x0 = Math.min(b.x0, o.args[0]); b.x1 = Math.max(b.x1, o.args[0]);
        b.y0 = Math.min(b.y0, o.args[1]); b.y1 = Math.max(b.y1, o.args[1]); } });
      console.log(JSON.stringify(b));
    """)
    # pad is [58, 16, 8, 40] on a 1200x760 canvas
    assert got["x0"] >= 58 - 0.5 and got["x1"] <= 1200 - 16 + 0.5
    assert got["y0"] >= 8 - 0.5 and got["y1"] <= 760 - 40 + 0.5


def test_a_gap_in_a_series_lifts_the_pen(page):
    """Bug 2. Two nulls mid-series must break the control line into two
    subpaths — one moveTo per run, not one for the whole trace."""
    got = _run_headless(page, """
      const p = pass();
      let paths = [], cur = null;
      p.forEach(o => {
        if (o.op === 'beginPath') { cur = {moves: 0, stroke: null}; paths.push(cur); }
        else if (cur) { if (o.op === 'moveTo') cur.moves++;
                        else if (o.op === 'stroke') cur.stroke = o.stroke; }
      });
      const white = paths.filter(q => String(q.stroke).toLowerCase() === '#ffffff');
      console.log(JSON.stringify(white.map(q => q.moves)));
    """)
    assert got, "the control line was never drawn"
    assert max(got) >= 2, f"expected a broken line, got moveTo counts {got}"


def test_hiding_the_members_removes_exactly_the_member_strokes(page):
    """The layer toggle is the reason the page exists.

    Counted by the spaghetti's translucent alpha rather than by total strokes:
    hiding the members also rescales the panel to the guidance lines, which
    changes how many gridlines the y-axis draws. That rescale is wanted — it is
    why the mean stops sitting in the middle of a band that is no longer there
    — but it means a raw stroke count moves for two reasons at once."""
    got = _run_headless(page, """
      const mem = () => pass().filter(o => o.op === 'stroke' && o.alpha < 0.5).length;
      const grid = () => pass().filter(o => o.op === 'stroke' && o.alpha >= 0.5).length;
      const before = {mem: mem(), grid: grid()};
      r.click('[data-layer="members"]');
      const after = {mem: mem(), grid: grid()};
      console.log(JSON.stringify({before: before, after: after}));
    """)
    assert got["before"]["mem"] == 12          # the whole spaghetti mass
    assert got["after"]["mem"] == 0            # ... gone
    assert got["after"]["grid"] > 0            # ... and the panel still draws


# ---------------------------------------------------------------------------
# Marks
#
# Every one of these shipped wrong the first time, and all five were visible
# in a single real KRMG run: a wind-direction panel filled with vertical
# stripes, cloud bases joined into ceilings nobody observed, no precipitation
# panel at all, and legend chips for elements the station never reported.
# ---------------------------------------------------------------------------
def test_a_circular_series_is_never_joined():
    """Wind direction wraps 350 -> 10. Drawn as a line, every wrap is a stripe
    down the full height of the panel; the figure scatters it for exactly this
    reason, so the payload has to say 'dots'."""
    n = 8
    d = [350.0, 10.0, 20.0, 5.0, 355.0, 340.0, 15.0, 30.0]
    pay = W.build_payload(
        meta={}, times=_times(n),
        panels=[W.panel("wdir", "Wind direction", unit="°",
                        yticks=[(0, "N"), (90, "E"), (180, "S"), (270, "W"), (360, "N")],
                        series_=[W.series("dir", "Direction", d, "#FFD700",
                                          1.6, mode="dots")])])
    p = pay["panels"][0]
    assert p["series"][0]["mode"] == "dots"
    assert [t[1] for t in p["yticks"]] == ["N", "E", "S", "W", "N"]


def test_pinned_ticks_pin_the_range_too(page_compass):
    """A compass has to read N..N whether or not the wind ever blew north — if
    the range were fitted to the data the ladder would slide off the axis."""
    got = _run_headless(page_compass, """
      const p = pass();
      const labels = p.filter(o => o.op === 'fillText').map(o => o.args[0]);
      console.log(JSON.stringify({labels: labels.filter(t => 'NESW'.includes(t) && t.length === 1)}));
    """)
    assert got["labels"][:5] == ["N", "E", "S", "W", "N"]


def test_dots_and_bars_draw_marks_not_a_polyline(page_compass):
    """'dots' must emit arcs and no connecting stroke; 'bars' must emit filled
    rectangles rising from the panel floor."""
    got = _run_headless(page_compass, """
      const p = pass();
      let arcs = 0, rects = 0, dirStrokes = 0;
      let cur = null;
      p.forEach(o => {
        if (o.op === 'arc') arcs++;
        else if (o.op === 'fillRect') rects++;
        else if (o.op === 'stroke' && String(o.stroke).toLowerCase() === '#ffd700') dirStrokes++;
      });
      console.log(JSON.stringify({arcs, rects, dirStrokes}));
    """)
    assert got["arcs"] >= 8, "the direction samples were not drawn as marks"
    assert got["dirStrokes"] == 0, "a circular series was joined into a line"
    assert got["rects"] >= 4 + 2, "the bar series drew no bars"


def test_a_trace_the_station_never_reported_does_not_ship():
    """An all-null column draws nothing but still claims a legend chip, and a
    chip that does nothing when clicked reads as a broken page. Georgia in
    August has no wind chill."""
    n = 6
    pay = W.build_payload(
        meta={}, times=_times(n),
        panels=[_panel(series_=[
            W.series("t", "Temperature", [70.0] * n, "#f00", 2.0),
            W.series("wc", "Wind chill", [None] * n, "#0ff", 1.6)])])
    keys = [s["key"] for s in pay["panels"][0]["series"]]
    assert keys == ["t"]


def test_a_panel_with_nothing_left_to_draw_is_dropped():
    """...and once its only trace is gone, the panel is an empty labeled frame,
    which reads as a failed fetch rather than an absent element."""
    n = 6
    pay = W.build_payload(
        meta={}, times=_times(n),
        panels=[_panel(),
                W.panel("ice", "Ice accretion (in)",
                        series_=[W.series("ice", "Ice", [None] * n, "#fff", 2.0)])])
    assert [p["key"] for p in pay["panels"]] == ["t"]


# ---------------------------------------------------------------------------
# The figure and the page have to agree
# ---------------------------------------------------------------------------
def test_plume_envelopes_match_the_figures():
    """The PNG and the HTML both take their percentiles from plume_stats. If
    that ever forks, the interactive spread quietly disagrees with the drawn
    one and nothing on screen says so."""
    gefs = pytest.importorskip("gefs_plume_meteogram")
    rng = np.random.default_rng(9)
    data = 80 + rng.normal(0, 4, (21, 30))
    data[3, :] = np.nan                       # a member that never posted
    p10, p25, p50, p75, p90, mean = gefs.plume_stats(data)

    finite = np.isfinite(data)
    for s in range(data.shape[1]):
        col = data[finite[:, s], s]
        assert p10[s] == pytest.approx(np.percentile(col, 10))
        assert p90[s] == pytest.approx(np.percentile(col, 90))
        assert mean[s] == pytest.approx(col.mean())
