"""Interactive track map export: the geography has to be in the same frame as
the tracks, and the legend has to actually control what draws.

THE BUGS THESE PIN.

1. The dateline. ATCF stores East longitude past 180 as (E - 360), so a West
   Pacific track flips sign mid-forecast. Drawn raw, the line runs straight
   across the whole map — the same ~360 degree jump tropical_atl normalizes
   before it draws its cone. The payload unwraps per track, which leaves
   longitudes legitimately outside [-180, 180], and the COASTLINE then has to
   be offered in that frame too or Asia lands on the wrong side of the map.

2. Aspect. cartopy's PlateCarree draws with an equal aspect. Stretching the
   data frame to fill whatever pane the user dragged is simply the wrong shape
   for a coastline, and a recurving track reads wrong with it. The fix must
   also not creep the frame outward a little more on every resize.

3. The legend is the whole point. A chip that dims but does not change what is
   drawn is worse than no chip.
"""
import json
import os
import re
import shutil
import subprocess

import numpy as np
import pytest

import fb_track_web as K
import fb_web_assets

HERE = os.path.dirname(os.path.abspath(__file__))
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")


def _t(lat0=16.0, lon0=170.0, n=12, dlon=1.4):
    return {"lat": [lat0 + 0.4 * i for i in range(n)],
            "lon": [((lon0 + dlon * i + 180) % 360) - 180 for i in range(n)],
            "fhr": [6.0 * i for i in range(n)],
            "vmax": [40.0 + 4 * i for i in range(n)],
            "mslp": [1000.0 - 3 * i for i in range(n)]}


# ---------------------------------------------------------------------------
# Payload
# ---------------------------------------------------------------------------
def test_a_dateline_crosser_stays_one_continuous_line():
    """Bug 1. Raw ATCF longitudes flip from +179 to -179; the payload has to
    hand the viewer one monotonic run or the track draws across the map."""
    tr = K.track("gfs", "GFS", "deterministic", _t(lon0=170.0, dlon=2.0))
    lons = tr["lon"]
    steps = [abs(lons[i + 1] - lons[i]) for i in range(len(lons) - 1)]
    assert max(steps) < 180, f"a 360 degree jump survived: {lons}"
    assert max(lons) > 180, "the test track never actually crossed the dateline"


def test_the_frame_spans_the_unwrapped_longitudes():
    """The map's world is computed in Python so an empty or single-point run
    still opens on something sane — and so it agrees with the unwrap."""
    pay = K.build_payload(meta={},
                          tracks=[K.track("a", "A", "det", _t(lon0=170.0, dlon=2.0))])
    lo0, lo1, la0, la1 = pay["frame"]
    assert lo0 < 170 and lo1 > 180          # continuous across the dateline
    assert la1 > la0


def test_a_storm_that_has_barely_moved_still_gets_a_readable_box():
    """A tight forecast would otherwise open on a box a few tenths of a degree
    wide, which reads as a rendering fault rather than as agreement."""
    tiny = {"lat": [20.0, 20.05], "lon": [-60.0, -60.05],
            "fhr": [0.0, 6.0], "vmax": [50.0, 51.0], "mslp": [990.0, 989.0]}
    pay = K.build_payload(meta={}, tracks=[K.track("a", "A", "det", tiny)])
    lo0, lo1, la0, la1 = pay["frame"]
    assert lo1 - lo0 >= 6 and la1 - la0 >= 6


def test_points_without_a_position_are_dropped_with_their_columns():
    """The viewer draws and hit-tests without guarding every element, so a
    point with no lat/lon must not be in the payload — and dropping it has to
    take that point's tau and intensity with it."""
    d = _t(n=5)
    d["lat"][2] = float("nan")
    tr = K.track("a", "A", "det", d)
    assert len(tr["lat"]) == 4
    assert len(tr["fhr"]) == 4 and len(tr["vmax"]) == 4
    assert tr["fhr"] == [0.0, 6.0, 18.0, 24.0]      # 12 h went with the point


def test_category_colors_match_the_figures():
    """A dot on the interactive map has to be the color the PNG gave that same
    point, or the two disagree about what a storm is."""
    trop = pytest.importorskip("tropical_atl")
    for v in (20, 33, 34, 63, 64, 82, 83, 95, 96, 112, 113, 136, 137, 160):
        assert K.category(v)[0] == trop.get_category_color(v)[0], f"at {v} kt"


def test_nan_never_reaches_the_json():
    d = _t(n=4)
    d["vmax"][1] = float("nan")
    d["mslp"][2] = -9999.0                       # the ATCF missing flag
    pay = K.build_payload(meta={"storm_name": "X", "lat": float("nan")},
                          tracks=[K.track("a", "A", "det", d)])
    blob = json.dumps(pay, allow_nan=False)      # must not raise
    assert "NaN" not in blob
    assert pay["tracks"][0]["vmax"][1] is None
    assert pay["tracks"][0]["mslp"][2] is None


def test_write_viewer_bakes_a_self_contained_page(tmp_path):
    pay = K.build_payload(meta={"title": "AL09"},
                          tracks=[K.track("a", "A", "det", _t())])
    out = K.write_viewer(pay, str(tmp_path / "t.html"))
    html = open(out, encoding="utf-8").read()

    assert K.PLACEHOLDER not in html and K.COAST_TOKEN not in html
    assert fb_web_assets.CORE_CSS_TOKEN not in html
    assert fb_web_assets.CORE_JS_TOKEN not in html
    assert "var COAST = [[[" in html               # the geography really came along
    assert "http://" not in html and "https://" not in html.replace("http://www.w3.org", "")


def test_the_coastline_is_single_sourced_from_the_picker_geometry():
    """Two copies of a 57 KB polyline set drift silently; this is the same
    reasoning sector_map.py gives for AST-extracting its boxes out of sat.py.
    The one copy is fb_pickmap_geo, which the Qt picker maps draw straight and
    this viewer gets a JS transcription of."""
    import fb_pickmap_geo
    js = fb_web_assets.coastline_js()
    arr = json.loads(js[len("var COAST = "):-1])
    assert len(arr) == len(fb_pickmap_geo.COAST) > 50
    assert all(len(seg) == 2 and len(seg[0]) == len(seg[1]) for seg in arr)
    assert arr[0][0] == list(fb_pickmap_geo.COAST[0][0])


# ---------------------------------------------------------------------------
# The emitted page, run under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


def _run_headless(html_path, script, width=1000, height=700):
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
    """A WPac-shaped run: 4 named aids plus a 10-member ensemble, crossing the
    dateline, with an official track and a best-track history behind it."""
    tracks = []
    for i, nm in enumerate(["GFS", "ECMWF", "UKMET", "HWRF"]):
        tracks.append(K.track(nm.lower(), nm, "deterministic",
                              _t(lat0=16 + i * 0.2, lon0=170 + i * 0.3),
                              color="#00BFFF", width=2.0, init=2026081512))
    for m in range(10):
        tracks.append(K.track(f"gefs{m:02d}", f"GEFS {m:02d}", "gefs",
                              _t(lat0=15.5 + m * 0.15, lon0=169 + m * 0.2),
                              color="#7f8fa6", width=1.0))
    pay = K.build_payload(
        meta={"title": "TY TEST", "slug": "t"},
        tracks=tracks,
        groups=[K.group("deterministic", "Deterministic", "#00BFFF", "model"),
                K.group("gefs", "GEFS", "#7f8fa6", "ensemble")],
        history={"lat": [14.0, 15.0, 16.0], "lon": [166.0, 168.0, 170.0],
                 "vmax": [30.0, 35.0, 40.0]},
        official=_t(lat0=16.1, lon0=170.1))
    out = tmp_path_factory.mktemp("web") / "track.html"
    return K.write_viewer(pay, str(out))


def test_canvas_is_sized_to_the_pane(page):
    got = _run_headless(page, "console.log(JSON.stringify(r.canvas('bg').size));")
    assert got == [1000, 700]


def test_the_view_keeps_square_degrees(page):
    """Bug 2. One degree of longitude and one of latitude must occupy the same
    number of pixels, and must still do so after a run of resizes."""
    got = _run_headless(page, """
      // Read the view straight out of the drawn graticule: the pixel gap
      // between two lon gridlines and two lat gridlines must match.
      const p = pass();
      const vert = [], horiz = [];
      for (let i = 0; i < p.length - 2; i++) {
        if (p[i].op === 'moveTo' && p[i+1].op === 'lineTo' && p[i+2].op === 'stroke') {
          const [x0,y0] = p[i].args, [x1,y1] = p[i+1].args;
          if (Math.abs(x0-x1) < 0.01 && Math.abs(y0-y1) > 50) vert.push(x0);
          if (Math.abs(y0-y1) < 0.01 && Math.abs(x0-x1) > 50) horiz.push(y0);
        }
      }
      vert.sort((a,b)=>a-b); horiz.sort((a,b)=>a-b);
      const dv = vert.length>1 ? vert[1]-vert[0] : null;
      const dh = horiz.length>1 ? horiz[1]-horiz[0] : null;
      console.log(JSON.stringify({dv: dv, dh: dh, nv: vert.length, nh: horiz.length}));
    """)
    assert got["nv"] > 1 and got["nh"] > 1, "no graticule was drawn"
    # Same degree step on both axes, so the pixel spacing has to match.
    assert abs(got["dv"] - got["dh"]) < 0.5, got


def test_hiding_all_guidance_removes_every_track(page):
    """Bug 3."""
    got = _run_headless(page, """
      const before = pass().filter(o => o.op === 'stroke').length;
      const cnt0 = r.el('leg-count').textContent;
      r.click('#btn-none');
      const after = pass().filter(o => o.op === 'stroke').length;
      const cnt1 = r.el('leg-count').textContent;
      r.click('#btn-all');
      const back = pass().filter(o => o.op === 'stroke').length;
      console.log(JSON.stringify({before, after, back, cnt0, cnt1}));
    """)
    assert got["before"] - got["after"] == 14      # 4 aids + 10 members
    assert got["back"] == got["before"]
    assert got["cnt0"] == "14 / 14 shown"
    assert got["cnt1"] == "0 / 14 shown"


def test_the_coastline_is_drawn_in_the_tracks_longitude_frame(tmp_path):
    """Bug 1, the other half.

    After the unwrap a track legitimately sits past +180, and the coastline —
    stored in plain [-180, 180] — then has to be offered at a +360 shift or
    the land under the storm simply is not drawn.

    The frame is deliberately the Bering Strait: Chukotka is stored at
    -180..-170, which lands at 180..190 once shifted, so this frame CANNOT be
    satisfied without the shift. (An open-ocean West Pacific box would pass
    whether the shift worked or not, which is how this test first fooled
    itself.)"""
    n = 10
    tr = {"lat": [63.0 + 0.5 * i for i in range(n)],
          "lon": [((176.0 + 1.2 * i + 180) % 360) - 180 for i in range(n)],
          "fhr": [6.0 * i for i in range(n)],
          "vmax": [45.0] * n, "mslp": [990.0] * n}
    pay = K.build_payload(meta={"title": "Bering"},
                          tracks=[K.track("a", "A", "det", tr)])
    assert pay["frame"][1] > 180, "the fixture never crossed the dateline"
    out = K.write_viewer(pay, str(tmp_path / "bering.html"))

    got = _run_headless(out, """
      // Coast paths are stroked in the coast color; count the ones with a
      // vertex inside the plot box.
      const p = pass();
      let inBox = 0, cur = null;
      p.forEach(o => {
        if (o.op === 'beginPath') cur = [];
        else if (cur && (o.op === 'moveTo' || o.op === 'lineTo')) cur.push(o.args);
        else if (o.op === 'stroke' && String(o.stroke).toLowerCase() === '#5b7c96') {
          if (cur && cur.some(a => a[0] >= 0 && a[0] <= 1000 && a[1] >= 0 && a[1] <= 700)) inBox++;
          cur = null;
        }
      });
      console.log(JSON.stringify({inBox: inBox}));
    """)
    assert got["inBox"] > 0, "no coastline landed in a frame that runs past 180E"
