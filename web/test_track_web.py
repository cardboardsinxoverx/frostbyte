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

import fb_track_web as K
import fb_web_assets

HERE = _fb_sources.ROOT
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


# ---------------------------------------------------------------------------
# 4. The official forecast has to actually reach the page.
#
# The overlay a forecaster looks for first is the agency's own track, and it
# was missing from every viewer this module has ever written. Not dropped by
# the drawing code -- never put in the payload: emit_from_product read the
# forecast as a LIST OF PER-TAU DICTS and filtered it with isinstance(dict),
# while what all three basins hand over (and what create_plot itself indexes)
# is a DICT OF PARALLEL ARRAYS. Iterating that yields its keys, no key is a
# dict, the filter came back empty, and `official` was None. Silently: the
# toolbar still lit an Official button over an overlay that was not there.
# ---------------------------------------------------------------------------
def _basin_shaped_forecast():
    """What tropical_atl / _epac / _wpac actually build -- see each module's
    `official_forecast = {...}` off the a-deck, and build_consensus_forecast's
    return. Numpy arrays, because that is what comes out of the deck."""
    return {"lat": np.array([16.0, 16.8, 17.9, 19.4]),
            "lon": np.array([170.0, 171.2, 172.9, 175.1]),
            "fhr": np.array([0.0, 12.0, 24.0, 36.0]),
            "vmax": np.array([45.0, 55.0, 65.0, 70.0]),
            "mslp": np.array([1000.0, 993.0, 984.0, 979.0]),
            "init": "2026081512"}


def test_the_basins_own_forecast_shape_reaches_the_payload():
    """A dict of parallel arrays is THE shape in this codebase. If this ever
    goes back to None the Official overlay is gone again, everywhere."""
    got = K._official_track(_basin_shaped_forecast())
    assert got is not None, "the shape every basin sends was read as empty"
    assert len(got["lat"]) == 4 and len(got["lon"]) == 4
    assert got["fhr"] is not None and got["vmax"] is not None


def test_a_list_of_per_tau_dicts_still_works():
    """The shape the old code was written for. Nothing in the tree sends it
    today, but it costs three lines to keep and the next caller may."""
    got = K._official_track([
        {"tau": 0, "lat": 16.0, "lon": 170.0, "wind": 45, "pres": 1000},
        {"tau": 12, "lat": 16.8, "lon": 171.2, "wind": 55, "pres": 993}])
    assert got["lat"] == [16.0, 16.8]
    assert got["fhr"] == [0, 12], "tau was not accepted for fhr"
    assert got["vmax"] == [45, 55], "wind was not accepted for vmax"
    assert got["mslp"] == [1000, 993], "pres was not accepted for mslp"


def test_nothing_drawable_is_still_none():
    for empty in (None, {}, [], 0, [1, 2, 3], {"init": "x"}):
        assert K._official_track(empty) is None, empty


def test_emit_from_product_carries_the_official_track(tmp_path):
    """End to end through the adapter every basin calls, with the arguments
    it calls it with."""
    png = str(tmp_path / "WP012026_typhoon_test_geps_tracks_20260815_120000.png")
    open(png, "w").close()
    out = K.emit_from_product(
        {"GEFS 00": _t(), "GEFS 01": _t(lat0=16.4)},
        ["#00BFFF", "#FFD700"], png, "WP012026", "TEST",
        "Typhoon TEST GEPS Tracks",
        official_forecast=_basin_shaped_forecast(),
        obs_lats=[14.0, 15.0], obs_lons=[166.0, 168.0], obs_vmax=[30.0, 35.0],
        is_ensemble=True, ensemble_name="GEPS", out_dir=str(tmp_path))
    html = open(out, encoding="utf-8").read()
    i = html.index('id="fb-track"')
    i = html.index(">", i) + 1
    pay = json.loads(html[i:html.index("</script>", i)].replace("<\\/", "</"))
    assert pay["official"], "the official forecast did not reach the viewer"
    assert len(pay["official"]["lat"]) == 4
    # and the frame has to have grown to hold it, or it draws off-map
    assert pay["frame"][3] >= 19.4, pay["frame"]


def test_the_official_overlay_draws(page):
    """The payload half is above; this is the canvas. #FF3B30 at 3.2 px is
    the official centerline and nothing else in the viewer wears it."""
    got = _run_headless(page, """
      const p = pass().filter(o => o.op === 'stroke' && o.stroke === '#FF3B30');
      console.log(JSON.stringify({n: p.length, lw: p.length ? p[0].lw : null}));
    """)
    assert got["n"] >= 1, "the official forecast was not drawn"
    assert abs(got["lw"] - 3.2) < 0.01, got


# ---------------------------------------------------------------------------
# 5. A coastline is a POLYLINE set, not a polygon set.
#
# COAST is Natural Earth's 10m `coastline`: 4069 strands, of which ~52 are
# open -- a continent's coast runs from wherever the source cut it to wherever
# it cut it again. closePath() on those draws a chord from one end back to the
# other, and mainland Asia's runs from the South China coast to the Sea of
# Okhotsk: a grey diagonal straight across a West Pacific track map, with a
# filled wedge under it.
# ---------------------------------------------------------------------------
def test_open_coast_strands_are_not_closed_into_chords(tmp_path):
    """The drawn proof: every fill in the coastline pass must belong to a path
    whose first and last point are the same. A count is what catches this --
    the chord is one lineTo among thousands and looks like coastline."""
    pay = K.build_payload(
        meta={"title": "chord test", "slug": "c"},
        tracks=[K.track("a", "A", "g", {"lat": [22.0, 30.0, 40.0],
                                        "lon": [115.0, 125.0, 140.0]},
                        color="#00BFFF")])
    html = K.write_viewer(pay, str(tmp_path / "c.html"))
    got = _run_headless(html, """
      const p = pass();
      // Walk the coastline pass: each beginPath starts a strand, and a fill
      // means the viewer decided that strand was a ring. Compare the first
      // moveTo with the last lineTo of the same path.
      let open_filled = 0, rings_filled = 0, strokes = 0;
      let first = null, last = null, filled = false;
      function close() {
        if (first && filled) {
          const d = Math.hypot(first[0]-last[0], first[1]-last[1]);
          if (d > 1.0) open_filled++; else rings_filled++;
        }
        first = null; last = null; filled = false;
      }
      for (const o of p) {
        if (o.op === 'beginPath') { close(); }
        else if (o.op === 'moveTo') { if (!first) first = o.args; last = o.args; }
        else if (o.op === 'lineTo') { last = o.args; }
        else if (o.op === 'fill' && o.fill === '#16232f') filled = true;
        else if (o.op === 'stroke' && o.stroke === '#5b7c96') strokes++;
      }
      close();
      console.log(JSON.stringify({open_filled, rings_filled, strokes}));
    """)
    assert got["strokes"] > 100, "the coastline stopped drawing altogether"
    assert got["rings_filled"] > 50, "islands lost their land fill"
    assert got["open_filled"] == 0, (
        "an open coastline strand was closed and filled — that chord is the "
        "diagonal across the map")


# ---------------------------------------------------------------------------
# 6. A layer button with nothing behind it must not look switched on.
#
# LAYER's defaults are all-on, and the buttons lit from them, so a spaghetti
# page with no cone showed a lit Cone button that did nothing in either
# direction. An overlay that is switched on and not drawn is exactly what a
# bug looks like from the outside, which is how this one was reported.
# ---------------------------------------------------------------------------
def _layer_state(html):
    return _run_headless(html, """
      const out = {};
      (r.doc._all || []).forEach(function (e) {
        if (e.dataset && e.dataset.layer)
          out[e.dataset.layer] = {on: !!e._classes.on, off: !!e.disabled};
      });
      console.log(JSON.stringify(out));
    """)


def test_a_layer_the_product_lacks_is_dimmed_not_lit(tmp_path):
    pay = K.build_payload(
        meta={"title": "no cone", "slug": "n"},
        tracks=[K.track("a", "A", "g", _t(), color="#00BFFF")],
        history={"lat": [14.0, 15.0], "lon": [166.0, 168.0], "vmax": [30.0, 35.0]})
    got = _layer_state(K.write_viewer(pay, str(tmp_path / "n.html")))
    assert got["cone"] == {"on": False, "off": True}, got["cone"]
    assert got["official"] == {"on": False, "off": True}, got["official"]
    assert got["tracks"]["on"] and not got["tracks"]["off"]
    assert got["history"]["on"] and not got["history"]["off"]


def test_a_layer_the_product_has_is_live(page):
    got = _layer_state(page)
    for k in ("tracks", "official", "history", "dots"):
        assert not got[k]["off"], f"{k} was dimmed on a page that carries it"
    assert got["official"]["on"], "the official overlay came up switched off"


# ---------------------------------------------------------------------------
# 7. The emitted page has to be able to say what it is.
#
# A basin run writes one viewer per storm per product -- seventeen off one
# pass -- and the GUI offers a button for each. They were all labeled with the
# verb ("Interactive") because the only identity in the FILE was the template's
# family title, the same on all seventeen.
# ---------------------------------------------------------------------------
def test_the_page_titles_itself_after_the_product(tmp_path):
    pay = K.build_payload(
        meta={"title": "KROVANH (WP222026) — Tropical Storm KROVANH GEPS Tracks",
              "slug": "k"},
        tracks=[K.track("a", "A", "g", _t(), color="#00BFFF")])
    html = open(K.write_viewer(pay, str(tmp_path / "k.html")), encoding="utf-8")
    head = html.read(8192)                    # the GUI only reads this much
    html.close()
    m = re.search(r"<title>(.*?)</title>", head, re.S)
    assert m, "no <title> in the first 8 KB — the GUI cannot name the button"
    assert "KROVANH" in m.group(1) and "GEPS" in m.group(1), m.group(1)


def test_a_payload_with_no_title_keeps_the_templates(tmp_path):
    pay = K.build_payload(meta={"slug": "x"},
                          tracks=[K.track("a", "A", "g", _t(), color="#00BFFF")])
    head = open(K.write_viewer(pay, str(tmp_path / "x.html")),
                encoding="utf-8").read(8192)
    assert "<title>FrostByte — Interactive Track Map</title>" in head


def test_hazards_ride_the_payload_with_their_holes_and_lines():
    """The viewer's WWA layer: zone fills keep their holes (rings drawn
    evenodd) and NHC breakpoint segments travel as polylines. The marine
    flag rides along so the viewer can paint water fainter than land."""
    from shapely.geometry import Polygon, LineString
    annulus = Polygon([(0, 0), (2, 0), (2, 2), (0, 2)],
                      holes=[[(0.5, 0.5), (1.0, 0.5), (1.0, 1.0), (0.5, 1.0)]])
    hz = K._hazard_wire([
        {"event": "Tropical Storm Watch", "color": "yellow", "marine": True,
         "geom": annulus},
        {"event": "Hurricane Watch", "color": "magenta",
         "geom": LineString([(-165.6, 23.5), (-163.8, 23.3)])},
        {"event": "junk", "color": "x", "geom": None},
    ])
    assert len(hz) == 2, "the geometry-less entry should be dropped"
    assert len(hz[0]["rings"]) == 2, "the hole was dropped from the union"
    assert hz[0]["marine"] is True
    assert hz[1]["lines"] and len(hz[1]["lines"][0]) == 2
    p = K.build_payload(meta={}, tracks=[], hazards=hz)
    assert p["hazards"][0]["event"] == "Tropical Storm Watch"
    assert K.build_payload(meta={}, tracks=[]).get("hazards") is None
