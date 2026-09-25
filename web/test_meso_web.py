"""The data-driven mesoanalysis viewer: the field goes on the wire, the
browser draws it.

THE RULES THESE PIN.

1. It ships DATA, not a picture. The page must carry the field itself, so the
   readout can answer "what is the wind here" from the array rather than from
   a pixel -- and so pan and zoom cost a canvas transform instead of a model
   fetch and a re-render.

2. The file is SELF-CONTAINED. Same rule the other viewers keep (see
   fb_web_assets): no CDN, no sidecar, because a forecaster mails the file or
   opens it on a box with no route to the internet.

3. Grids go as bytes, not JSON numbers. A world grid is a quarter million
   cells; as JSON text that is megabytes of decimal digits for a field whose
   useful precision is about a knot.

4. NO DATA and THE BOTTOM OF THE RANGE must not become the same byte. A
   quantizer that maps NaN to 0 and also maps the minimum to 0 paints missing
   data as calm air, which is the failure mode with no symptom.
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

import numpy as np
import pytest

import fb_meso_web


def _grid(res=0.5):
    gx, gy = np.meshgrid(np.arange(-180, 180, res), np.arange(-85, 85, res))
    u = 45 * np.exp(-((gy - 42) / 11.0) ** 2)
    v = 9 * np.sin(np.radians(gx * 3))
    return gx, gy, u, v


# ---------------------------------------------------------------------------
# Rules 3 and 4 -- the quantizer
# ---------------------------------------------------------------------------
def test_a_field_round_trips_within_a_knot():
    a = np.linspace(0, 250, 5000).reshape(50, 100)
    q = fb_meso_web._quantize(a, 0.0, 250.0)
    raw = np.frombuffer(base64.b64decode(q["b64"]), dtype="uint8")
    back = q["lo"] + (raw.astype(float) - 1) / 254.0 * (q["hi"] - q["lo"])
    assert np.max(np.abs(back.reshape(a.shape) - a)) < 1.0


def test_missing_data_is_not_calm_air():
    """Rule 4. NaN must land on the reserved byte, never on a value."""
    a = np.array([[np.nan, 0.0, 50.0]])
    q = fb_meso_web._quantize(a, 0.0, 50.0)
    raw = np.frombuffer(base64.b64decode(q["b64"]), dtype="uint8")
    assert raw[0] == 0, "NaN did not get the reserved byte"
    assert raw[1] != 0, "the bottom of the range collided with the NaN byte"
    assert raw[2] == 255


def test_an_all_nan_field_is_dropped_rather_than_faked():
    assert fb_meso_web._quantize(np.full((4, 4), np.nan)) is None


def test_a_flat_field_does_not_divide_by_zero():
    q = fb_meso_web._quantize(np.full((4, 4), 7.0))
    assert q is not None and q["hi"] > q["lo"]


# ---------------------------------------------------------------------------
# Rule 1 -- the payload carries the field
# ---------------------------------------------------------------------------
def test_the_payload_carries_the_grid_and_its_frame():
    gx, gy, u, v = _grid()
    t = fb_meso_web.tile(gx, gy, u, v)
    assert t["speed"] and t["u"] and t["v"]
    ny, nx = t["shape"]
    assert t["speed"]["w"] == nx and t["speed"]["h"] == ny
    lo, hi, la0, la1 = t["extent"]
    assert lo < hi and la0 < la1


def test_the_wire_grid_is_thinned_but_the_frame_is_not():
    """Thinning changes the SAMPLING, never the area the page thinks it has
    -- an extent that drifted would put every readout in the wrong place."""
    gx, gy, u, v = _grid(res=0.25)
    t = fb_meso_web.tile(gx, gy, u, v)
    ny, nx = t["shape"]
    assert nx < gx.shape[1] and ny < gx.shape[0], "no thinning happened"
    assert t["extent"][0] == pytest.approx(float(gx[0, 0]))
    assert t["extent"][2] == pytest.approx(float(gy[0, 0]))


def test_analysis_geometry_rides_along_as_vectors():
    """The jet axes that cost 17 minutes to rasterize are a few hundred
    vertices here -- and they stay Python's answer, not the page's."""
    gx, gy, u, v = _grid()
    axes = [{"pts": [[float(lo), 42.0] for lo in range(-180, 181, 5)],
             "cls": "PFJ"}]
    cores = [{"lon": -60.0, "lat": 44.0, "kt": 132.0, "cls": "PFJ",
              "superposed": True}]
    t = fb_meso_web.tile(gx, gy, u, v, axes=axes, cores=cores)
    assert len(t["axes"]) == 1 and len(t["axes"][0]["pts"]) == 73
    assert t["axes"][0]["cls"] == "PFJ"
    assert t["cores"][0]["sup"] is True and t["cores"][0]["kt"] == 132.0


# ---------------------------------------------------------------------------
# Rule 2 -- self-contained
# ---------------------------------------------------------------------------
def test_the_globe_will_not_scroll_smaller_than_the_whole_planet(tmp_path):
    """Past the fit the sphere just shrinks into a marble adrift in a dark
    pane — the frame already holds all the world there is.

    Asserted on the SHIPPED page rather than by driving it: the wheel handler
    closes over the camera, so there is no way in from outside the document to
    read O.R back. Reading the emitted file (not the template) is what proves
    the rule survives the bake."""
    gx, gy, u, v = _grid()
    out = fb_meso_web.emit(str(tmp_path), "poc",
                           [fb_meso_web.tile(gx, gy, u, v)])
    src = open(out, encoding="utf-8").read()
    # One definition of "fitted", shared by the opening framing and the floor.
    assert "function orthoFitR()" in src
    assert re.search(r"function fitOrtho\(\)\s*\{\s*O\.R\s*=\s*orthoFitR\(\)", src)
    # ...and the ortho branch of the wheel floors on it.
    assert re.search(r"O\.R\s*=\s*Math\.max\(\s*orthoFitR\(\)\s*,\s*O\.R\s*/\s*f\s*\)", src)


def test_the_emitted_page_reaches_for_nothing(tmp_path):
    gx, gy, u, v = _grid()
    out = fb_meso_web.emit(str(tmp_path), "poc",
                           [fb_meso_web.tile(gx, gy, u, v)],
                           meta={"title": "t", "source": "s", "valid": "v"})
    html = open(out, encoding="utf-8").read()
    urls = [x for x in re.findall(r"https?://[^\"'\s)]+", html)
            if not x.startswith("http://www.w3.org")]
    assert not urls, f"the page reaches out to {urls}"
    assert not re.findall(r"__FB_[A-Z_]*__", html), "a placeholder survived"
    assert "var COAST" in html, "no coastline geometry baked in"


def test_the_payload_survives_the_bake_as_parseable_json(tmp_path):
    gx, gy, u, v = _grid()
    out = fb_meso_web.emit(str(tmp_path), "poc",
                           [fb_meso_web.tile(gx, gy, u, v)])
    html = open(out, encoding="utf-8").read()
    m = re.search(r'id="fb-data">(.*?)</script>', html, re.S)
    assert m, "the payload block is not in the page"
    data = json.loads(m.group(1).replace("<\\/", "</"))
    assert data["tiles"][0]["speed"]["b64"] and data["tiles"][0]["shape"]


# ---------------------------------------------------------------------------
# Rule 4 -- stitching YOUR products, not one field pretending to be all of them
# ---------------------------------------------------------------------------
# The regions are not slices of one analysis: CONUS is RAP with the NAM 3 km
# nest, Europe is GFS+ICON-EU, each basin its own adapter. A stitched map has
# to keep them distinct -- which one drew a point decides what its numbers
# mean -- and has to work with only SOME of them built.
def _tile(box, res=1.0, **kw):
    lon = np.arange(box[0], box[1] + res, res)
    lat = np.arange(box[2], box[3] + res, res)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 30.0)
    v = np.zeros_like(gx)
    return fb_meso_web.tile(gx, gy, u, v, **kw)


def test_tiles_are_ordered_biggest_first():
    """Paint order IS the data's business: a tile added later must not be able
    to land under one it should cover."""
    world = _tile([-180, 180, -80, 80], res=2.0, name="Global")
    conus = _tile([-125, -66, 24, 50], name="CONUS")
    eu = _tile([-15, 42, 34, 72], name="Europe")
    p = fb_meso_web.payload([conus, world, eu])
    names = [t["name"] for t in p["tiles"]]
    assert names[0] == "Global", names
    assert set(names) == {"Global", "CONUS", "Europe"}
    areas = [t["area"] for t in p["tiles"]]
    assert areas == sorted(areas, reverse=True)


def test_each_tile_keeps_the_model_that_drew_it():
    """44 kt from RAP/NAM 3 km over Kansas and 44 kt from GFS over the
    mid-Atlantic are not the same claim."""
    conus = _tile([-125, -66, 24, 50], name="CONUS", source="NAM 3 km/RAP")
    atl = _tile([-98, -15, 2, 45], name="Atlantic", source="ICON/GFS")
    p = fb_meso_web.payload([conus, atl])
    by = {t["name"]: t["source"] for t in p["tiles"]}
    assert by["CONUS"] == "NAM 3 km/RAP"
    assert by["Atlantic"] == "ICON/GFS"


def test_a_regions_analysis_rides_with_that_region():
    """A tile's jet axes must not be able to draw over a region that never
    ran -- so they travel ON the tile, not in a shared bucket."""
    axes = [{"pts": [[-100.0, 40.0], [-90.0, 42.0]], "cls": "PFJ"}]
    conus = _tile([-125, -66, 24, 50], name="CONUS", axes=axes)
    atl = _tile([-98, -15, 2, 45], name="Atlantic")
    p = fb_meso_web.payload([conus, atl])
    got = {t["name"]: len(t["axes"]) for t in p["tiles"]}
    assert got == {"CONUS": 1, "Atlantic": 0}


def test_one_tile_is_a_valid_map():
    """"I know they aren't all made yet" -- whatever exists is the map."""
    p = fb_meso_web.payload([_tile([-125, -66, 24, 50], name="CONUS")])
    assert len(p["tiles"]) == 1


def test_a_stitched_map_needs_at_least_one_tile(tmp_path):
    with pytest.raises(ValueError):
        fb_meso_web.emit(str(tmp_path), "empty", [])


def test_emit_accepts_a_bare_tile(tmp_path):
    """A single product is the common case; wrapping it in a list by hand is
    a papercut, so emit takes either."""
    out = fb_meso_web.emit(str(tmp_path), "one",
                           _tile([-125, -66, 24, 50], name="CONUS"))
    data = json.loads(re.search(r'id="fb-data">(.*?)</script>',
                                open(out, encoding="utf-8").read(),
                                re.S).group(1).replace("<\\/", "</"))
    assert len(data["tiles"]) == 1


def test_tiles_may_differ_in_resolution():
    """A CONUS RAP tile is finer than an ocean-basin GFS one. Rasterizing them
    into one shared grid would throw the finer one away, so each keeps its
    own shape and the viewer blits them separately."""
    fine = _tile([-125, -66, 24, 50], res=0.25, name="CONUS")
    coarse = _tile([-180, 180, -80, 80], res=2.0, name="Global")
    assert fine["shape"] != coarse["shape"]
    p = fb_meso_web.payload([fine, coarse])
    assert {t["name"]: t["shape"] for t in p["tiles"]}["CONUS"] == fine["shape"]


# ---------------------------------------------------------------------------
# Rule 5 -- the view carries the CANVAS's aspect, not the data's
# ---------------------------------------------------------------------------
# lon2p/lat2p stretch whatever view they are given to fill the canvas, so a
# view shaped like the DATA draws the data distorted by however much the two
# disagree. Invisible while the only payload was one global tile (360 x 170 is
# about 2:1, and so was the pane); glaring the moment a stitched union was
# 360 x 71 in a 1.45:1 pane -- everything came out exaggerated three and a
# half times vertically, which reads as tiles landing in the wrong places.
#
# STRUCTURAL checks: there is no JS runner in this suite (test_picker_state
# records that the picker pages' JS used to run under node and that the port
# to QWidgets removed the need). These pin that the fitting exists and is
# used everywhere a view is established; the geometry itself was verified in
# the browser -- deg-per-pixel equal on both axes to 4 decimal places.
def _template():
    return open(fb_meso_web.TEMPLATE, encoding="utf-8").read()


def test_the_viewer_fits_the_view_to_the_canvas_aspect():
    js = _template()
    assert "function fitted(" in js, "no aspect fitting in the viewer"
    assert "cv.width" in js and "cv.height" in js


def test_every_view_reset_goes_through_the_fit():
    """Every way a view is (re-)established fits itself to the canvas —
    fitted(EX) for flat data, fitOrtho for the sphere. One of them skipping
    the fit is a map that looks right until you double-click it."""
    js = _template()
    assert js.count("fitted(EX)") >= 2, (
        "a flat view is being set without fitting it to the canvas")
    assert js.count("fitOrtho()") >= 3, (
        "an orbit view is being set without fitting the disc")


def test_the_planet_opens_as_a_sphere_and_sectors_go_flat():
    """A global payload orbits: orthographic, drag to spin, N/S for the
    poles. The FIELD globe now stays that sphere at every zoom (see
    test_the_field_globe_stays_a_globe); PlateCarree remains for regional
    payloads, which never leave the flat map, and for the STORM page's
    scroll-into-a-sector glide."""
    js = _template()
    assert "GLOBAL_DATA" in js and '(EX[1] - EX[0]) >= 300' in js
    assert "function PT(" in js and "function invPT(" in js
    assert "drawOrthoField" in js, "the sphere has no field on it"
    for probe in ('mode = "flat"', 'mode = "ortho"', "O.clat = "):
        assert probe in js, probe
    # N/S open the npolar/spolar DISCS: stereographic, pole at centre,
    # rim at 50, rotatable lon0 — the products' own framing, not just the
    # sphere parked over a pole
    for probe in ('"npolar"', '"spolar"', "nrim: 50", "srim: -50",
                  "Math.tan((90 - lat) / 2", "P.lon0"):
        assert probe in js, probe


def test_the_viewer_frames_the_union_of_the_tiles():
    """The map frames what was actually stitched, so it grows as regions are
    added rather than sitting inside a fixed world box."""
    js = _template()
    assert "Math.min(EX[0]" in js and "Math.max(EX[1]" in js


def test_height_lines_ride_the_tile_in_the_charts_dam():
    """Contours travel as geometry with the field: dam values integer, the
    points rounded for the wire, and a degenerate one-point 'line' dropped
    rather than shipped."""
    t = _tile([-125, -66, 24, 50], name="CONUS",
              hgt_lines=[{"dam": 912.0,
                          "pts": [[-100.123456, 40.98765], [-99.0, 41.0]]},
                         {"dam": 916, "pts": [[-90.0, 42.0]]}])
    assert t["hgt"] == [{"dam": 912,
                         "pts": [[-100.12, 40.99], [-99.0, 41.0]]}]


def test_a_picture_tile_still_carries_the_geometry():
    """map_tile copies every data channel the field tile computes — a new
    channel forgotten there would ship on the global view and silently
    vanish from the stitch."""
    keys = {"shape", "speed", "u", "v", "axes", "cores", "hgt", "streaks",
            "jmax", "fld", "fmeta", "marks", "hgt_unit", "centers", "obs",
            "tlines", "box", "box_meta"}
    import inspect
    src = inspect.getsource(fb_meso_web.map_tile)
    for k in keys:
        assert f'"{k}"' in src, f"map_tile does not carry {k}"


def test_a_product_field_rides_with_its_ramp_and_label():
    """Any chart product travels as `fld` + `fmeta`: quantized over the
    chart ladder's span, labeled, carrying the chart-sampled ramp — and the
    viewer paints and reads THAT field, not the wind, when one rides."""
    gx, gy = np.meshgrid(np.linspace(-10, 10, 21), np.linspace(0, 10, 11))
    fld = np.full(gx.shape, 5.0)
    t = fb_meso_web.tile(gx, gy, np.zeros_like(gx), np.zeros_like(gx),
                         field=fld,
                         fmeta={"label": "Vorticity (10⁻⁵/s)",
                                "lo": -20, "hi": 20,
                                "ramp": [[0, 0, 255], [255, 0, 0]]})
    assert t["fld"] is not None
    q = np.frombuffer(__import__("base64").b64decode(t["fld"]["b64"]),
                      dtype="uint8").astype("float64")
    v = t["fld"]["lo"] + (q[q > 0] - 1) / 254.0 * (t["fld"]["hi"]
                                                   - t["fld"]["lo"])
    assert abs(float(np.median(v)) - 5.0) < 0.2
    assert t["fmeta"]["label"].startswith("Vort")
    # and a tile WITHOUT a product field ships none
    t2 = _tile([-125, -66, 24, 50], name="CONUS")
    assert t2["fld"] is None and t2["fmeta"] is None
    js = _template()
    assert "frampc" in js, "the viewer never paints the product ramp"
    assert "tt.fmeta" in js and "s.flabel" in js, (
        "the readout does not answer in the product's own units")


def test_axes_keep_their_arrow_and_streaks_their_gray():
    """The arrow flag marks the seed's downstream run (the viewer draws the
    arrowhead there, chart-style), and a streak line carries the chart's
    gray with its class and rung."""
    t = _tile([-125, -66, 24, 50], name="CONUS",
              axes=[{"pts": [[-110.0, 40.0], [-100.0, 42.0]], "cls": "PFJ"},
                    {"pts": [[-100.0, 42.0], [-90.0, 41.0]], "cls": "STJ",
                     "arrow": True}],
              streaks=[{"kt": 90.0, "cls": "PFJ", "g": 0.25,
                        "pts": [[-105.5555, 41.0], [-104.0, 41.5]]}])
    assert "arrow" not in t["axes"][0]
    assert t["axes"][1]["arrow"] is True
    s = t["streaks"][0]
    assert (s["kt"], s["cls"], s["g"]) == (90, "PFJ", 0.25)
    assert s["pts"][0] == [-105.56, 41.0]



def test_a_jet_max_oval_rides_the_tile():
    """The green oval ships as a ring with its bounding rung, its star's
    zoom gate, and whether it closed (an arc is stroked, never hatched)."""
    ring = [[-100.0, 44.0], [-95.0, 46.0], [-90.004, 44.0], [-95.0, 42.0],
            [-100.0, 44.0]]
    t = _tile([-125, -66, 24, 50], name="CONUS",
              jmax=[{"kt": 120.0, "peak": 126.4, "seed": False,
                     "closed": True, "pts": ring},
                    {"kt": 90.0, "pts": ring[:2]}])
    assert len(t["jmax"]) == 1, "a two-point stub is not an oval"
    o = t["jmax"][0]
    assert (o["kt"], o["peak"], o["seed"], o["closed"]) == \
        (120, 126.4, False, True)
    assert o["pts"][2] == [-90.0, 44.0]
    assert _tile([-125, -66, 24, 50], name="CONUS")["jmax"] == []


def test_a_tiles_edges_feather_into_the_tile_beneath():
    """A regional tile blitted opaque over the basin under it puts a hard
    rectangle exactly where the meteorology has a handoff -- the map reads
    as a picture taped over another picture. Where a bigger tile holds the
    ground under a smaller one's edge, the viewer ramps the smaller tile's
    alpha across the engine's own ~1.5-degree feather instead. (Pixel
    behavior verified in the browser: solid red over solid blue ramps
    across the seam; the interior stays pure.)"""
    js = _template()
    assert "FEATHER_DEG = 1.5" in js, "the feather width drifted from the " \
        "engine's own blend handoff (weather_maps' ~1.5 deg)"
    assert "destination-out" in js, "no alpha ramp at the seams"
    assert js.count("featherTile(") >= 4, (
        "a tile path (image load, its error fallback, or the field-only "
        "paint) skips the feathering")


def test_political_borders_ride_the_bake():
    """Countries and states from the SAME Natural Earth cache the charts
    draw borders from, serialized like the coastline — and parseable, or
    the page dies at its second script tag."""
    import fb_web_assets
    js = fb_web_assets.borders_js()
    assert js.startswith("var BORDERS0 = ") and "var BORDERS1 = " in js
    m = re.match(r"var BORDERS0 = (.*?);var BORDERS1 = (.*?);$", js, re.S)
    b0, b1 = json.loads(m.group(1)), json.loads(m.group(2))
    assert b0 and b1, "empty borders on a machine with the chart cache"
    assert len(b0[0]) == 2 and len(b0[0][0]) >= 2     # [[lons],[lats]]


def test_the_cities_ride_the_bake_rank_first():
    """Natural Earth's populated places, as the rows the viewer labels
    from -- sorted by NE's scalerank then by population, because the
    viewer walks the list and stops at the first rank its zoom does not
    earn. A capital is flagged; the diacritics stay."""
    import fb_web_assets
    js = fb_web_assets.cities_js()
    assert js.startswith("var CITIES = ")
    rows = json.loads(js[len("var CITIES = "):-1])
    assert len(rows) > 7000, "the populated places did not bake"
    ranks = [c[3] for c in rows]
    assert ranks == sorted(ranks), "not rank-first"
    assert rows[0][0] == "Tokyo" and rows[0][5] == 1
    names = {c[0] for c in rows}
    assert "São Paulo" in names and "Riyadh" in names
    assert all(len(c) == 6 and -180 <= c[1] <= 180 and -90 <= c[2] <= 90
               for c in rows)


def test_the_roads_bake_in_two_tiers_the_world_over():
    """The trunk tier is cut on Natural Earth's own scalerank (plus every
    road it classes major), not on the major classes alone -- those exist
    mostly in North America and Europe, and the Middle East had 53 roads.
    The rest of the net rides as ROADS2."""
    import fb_web_assets
    js = fb_web_assets.roads_js()
    m = re.match(r"var ROADS = (.*?);\nvar ROADS2 = (.*?);$", js, re.S)
    assert m, "the two tiers are not on the wire"
    r1, r2 = json.loads(m.group(1)), json.loads(m.group(2))
    assert len(r1) > 15000 and len(r2) > len(r1)

    def mid_east(lines):
        return sum(1 for l in lines
                   if 25 < l[0][0] < 65 and 10 < l[1][0] < 45)
    assert mid_east(r1) > 1000, "the trunk tier is still North America's"
    assert mid_east(r2) > 1000


def test_state_lines_wait_for_the_zoom_that_earns_them():
    """Countries draw at every zoom; states/provinces only once the span
    tightens past 70° — at world scale they are noise laid over the jet,
    which is the thing the map exists to show."""
    js = _template()
    assert "BORDERS0" in js and "BORDERS1" in js
    assert "vspan < 70" in js, "state lines lost their zoom gate"


def test_the_theme_is_the_suites_own_look():
    """frostbyte_theme.json says every color the GUI uses lives there, and
    the viewer is not an exception: the chrome tokens come off that file
    (or the same fallbacks frostbyte_gui bakes in), and the fill ramp is
    the CHARTS' isotach colormap sampled at emit time — 'cool' runs cyan
    to magenta, and a hand-copied ramp in the template is how the web map
    stopped looking like the charts in the first place."""
    th = fb_meso_web.theme()
    lo, hi = th["ramp"][0], th["ramp"][-1]
    assert lo[1] > 200 and lo[2] > 200 and lo[0] < 60, lo    # cyan end
    assert hi[0] > 200 and hi[2] > 200 and hi[1] < 60, hi    # magenta end
    assert th["floor_kt"] == fb_meso_web.WIND_FILL_FLOOR_KT == 20.0
    for tok in ("bg", "surface", "text", "muted", "accent", "accent_bright"):
        assert th[tok].startswith("#"), tok


def test_the_theme_rides_every_payload():
    p = fb_meso_web.payload([_tile([-125, -66, 24, 50], name="CONUS")])
    assert p["theme"]["ramp"], "a FrostByte emit must look like FrostByte"


def test_the_viewer_honors_the_baked_theme():
    """Ramp, chrome and ink all switch on D.theme — and a payload from
    before the theme rode along still gets the original look rather than
    a half-themed page."""
    js = _template()
    assert "D.theme" in js, "the viewer never reads the theme"
    assert "TH.ramp" in js and "TH.floor_kt" in js
    assert "TH ? TH.bg" in js, "the ground is not themed"
    assert js.count("TH ?") >= 6, "some layer ignores the theme"


def test_the_viewer_draws_the_chart_not_a_heatmap():
    """The data view has to read like a FrostByte map: height contours in
    the chart's own dam with labels on zoom, and WMO barbs answered from
    the same arrays as the hover — feathers flipped south of the equator,
    exactly weather_maps' flip_barb=(lat<0) rule."""
    js = _template()
    assert "drawBarbs" in js, "no wind barbs in the viewer"
    assert "lat < 0" in js, "the barbs do not flip in the southern hemisphere"
    assert '|| "dam"' in js, "height contours are unlabeled"
    assert "s.name !== tt.name" in js, (
        "overlapping tiles can stack two barbs on one station")


def test_an_edge_with_nothing_beneath_stays_hard():
    """Feathering an outer border would fade real data into bare background,
    which reads as the field dying at the frame rather than as a model
    handoff. Only an edge whose full span rests on bigger tiles blends --
    and that backing is a UNION (CONUS's Gulf edge rests on East Pacific
    west of -75 and the Atlantic east of -100; neither alone crosses it),
    so the check must sweep intervals, not ask for a single covering tile."""
    js = _template()
    assert "function spans(" in js, "no union sweep over the backing tiles"
    assert "function featherEdges(" in js
    for probe in ("iv.w", "iv.e", "iv.s", "iv.n"):
        assert probe in js, f"edge {probe} is not separately decided"


def test_the_viewer_is_one_page_for_many_payloads():
    """Product switches are payload swaps (window.FB_LOAD), not page loads:
    the panel boots ONE viewer during the splash and hands it each product's
    data, so the camera — pan, zoom, spin, disc — survives a switch and an
    auto-refresh build lands without a flash. The boot itself rides the same
    road, and tile decodes from a superseded payload go quiet (the seq
    guard) — without it a slow product's images could land over the one
    asked for after it."""
    js = _template()
    assert "window.FB_LOAD" in js, "the viewer cannot take a payload swap"
    assert "function loadPayload(" in js
    assert 'loadPayload(FB.payload("fb-data"), true)' in js, (
        "the boot no longer rides the same road as a swap")
    assert js.count("seq !== _loadSeq") >= 2, (
        "a stale tile decode can paint over the newer payload")
    assert "if (first)" in js, "a swap re-fits the camera it should keep"


def test_the_colorbar_sits_clear_of_the_hud():
    """~26px of absolutely-positioned HUD chrome sits over the canvas
    bottom; the bar, its tick row and its label must all end above that
    (the first cut drew at H-46 and the ramp clipped mid-bar on screen)."""
    js = _template()
    # The placement lives in cbarGeom() since 2026-09-21 (the radar bar
    # stacks on it), so pin the number there AND that the bar reads it.
    geom = js[js.index("function cbarGeom()"):]
    geom = geom[:geom.index("\n  }")]
    # ...measured since 2026-09-22, and on the same line the FrostByte
    # mark signs on (markY), so the two bottom corners read as one row
    assert "by: markY() - 48" in geom, (
        "the colorbar is back under the HUD overlay")
    assert "Math.max(HUD_BAND, BOTTOM_PX)" in js, (
        "the bottom band no longer floors at the hud")
    bar = js[js.index("function drawColorbar()"):]
    bar = bar[:bar.index("\n  }")]
    assert "cbarGeom()" in bar, "the colorbar stopped using its shared geometry"


def test_contours_wear_the_charts_one_treatment():
    """draw_isobars' NCEP black-on-white — a 1.4 px core inside a 2.6 px
    white casing, labels set INTO the line (inline, rotated with it, black
    behind a white halo, the line breaking around them) — is the suite-wide
    rule for every pressure/height family on the charts. The viewer draws
    the same lines and numbers the same way, instead of a thin translucent
    line with gray mono text floating beside it."""
    js = _template()
    assert "ctx.lineWidth = 2.6" in js and "ctx.lineWidth = 1.4" in js, (
        "the isobar/height family lost its cased chart weights")
    assert "strokePtsGapped" in js, (
        "the contour no longer breaks around its own inline labels")
    assert "measureText" in js and "rotate(hlbl" in js, (
        "labels are no longer set into and along the line")


def test_the_fill_is_resampled_by_value_not_stretched():
    """One pixel per grid node stretched to the screen went blurry on zoom
    ("this is blurry when you zoom in"); the charts never blur because
    contourf re-rasterizes the FIELD at output resolution. The viewer does
    the same now: bilinear value sampling per screen pixel through the
    chart's ramp — flat mode always, the sphere and the polar discs on the
    settled full-quality frame — with values feathered across the model
    handoffs the way the engine blends them. Wheel bursts render at
    quarter work with a settle repaint, or every tick costs ~170 ms."""
    js = _template()
    assert "function drawFlatField(" in js and "function fieldRGBA(" in js, (
        "the flat fill is a stretched picture again")
    assert "function bilinVal(" in js, "no value interpolation between nodes"
    assert "drawCoarseThenFine" in js, (
        "wheel bursts pay full-resolution sampling per tick")


def test_polar_locations_get_the_polar_charts():
    """'Use the POLAR charts for the POLAR locations of the earth': the
    npolar/spolar disc framings survive as DELIBERATE destinations — the
    N/S keys — now that no page glides anywhere on the wheel. What must
    never come back is the wheel deciding a mode for you: the whole
    handler carries no mode assignment on the way in."""
    js = _template()
    assert '"npolar"' in js and '"spolar"' in js, (
        "the polar disc framings themselves went missing")
    assert re.search(r'key.*[Nn]\b|"n"|"N"', js), (
        "no key route into the polar discs survives")
    wheel = js.split('cv.addEventListener("wheel"', 1)[1]
    wheel = wheel.split(", {passive: false});", 1)[0]
    assert 'mode = "flat"' not in wheel and \
        'mode = cn[1] > 60' not in wheel, (
        "the wheel is choosing projections again")


def test_every_globe_stays_a_globe():
    """Evan, 2026-09-06: 'just stay as the globe when you zoom in and
    out' — and later, at the storm page's surviving glide: 'i want it a
    GLOBE completely. none of this switch to landscape view crap.' So
    BOTH pages now: the wheel never changes modes — no glide into the
    flat sector view, no polar-disc handoff — it only changes how close
    you stand, anchored on the ground under the cursor (project, pan the
    residual, iterate), on every payload the viewer serves. The SG gate
    that kept the storm page's glide is gone WITH the glide."""
    js = _template()
    wheel = js.split('cv.addEventListener("wheel"', 1)[1]
    wheel = wheel.split(", {passive: false});", 1)[0]
    assert "spanNow() < 65" not in wheel, (
        "the storm page's glide threshold is back")
    assert not re.search(r"if\s*\(!SG\)\s*\{", wheel), (
        "the wheel is split by page again — both stay globes now")
    # The cursor anchor — project, pan the residual, iterate — and only
    # on the way IN (O.R grew).
    assert "var q = PT(under[0], under[1]);" in wheel, (
        "zooming no longer anchors on the ground under the cursor")
    assert "under && O.R > oldR" in wheel, (
        "zooming OUT must not walk the centre")
    # And FB_VIEW answers the zoomed sphere honestly — the visible cap,
    # not the fixed 70° the un-zoomable sphere used to claim — which is
    # what lets the overlay fetcher hand a zoomed globe fine sheets.
    #
    # Read as the MECHANISM rather than as one line of source. This used to
    # pin `r = Math.min(70, spanNow() / 2)`, which met the letter of the
    # rule and not its point: spanNow() is pi times the degrees actually on
    # screen for an ortho view, and one radius was being applied to both
    # axes, so a wide pane showing 65x32 degrees reported a 101-degree
    # square and the fetcher sized the fine sheet for a view twice the real
    # one. The box is measured off the projection now (O.R * DEG pixels per
    # degree, W and H asked separately) and still clamped at the cap.
    # to the end of the file: FB_VIEW is the last thing the viewer defines,
    # and an inner "};" (the flat branch's) is not the end of it
    view = js.split("window.FB_VIEW = function", 1)[1]
    assert "O.R * DEG" in view, (
        "FB_VIEW no longer measures the sphere off its own projection — a "
        "zoomed globe cannot be handed sheets sized for the view it shows")
    assert "Math.min(70," in view, (
        "a zoomed-in sphere is claiming more than the visible cap again")
    assert "W / 2" in view and "H / 2" in view, (
        "the pane's two axes are one number again — a wide view reports a "
        "square nobody is looking at")


def test_wind_fill_binds_one_ceiling_across_the_composite():
    """The chart ramps its one frame to its one max; the stitched globe
    must do the same, or a 100 kt wind paints hotter inside a regional
    inset than on the world tile around it — magenta rectangles stamped
    exactly on the inset extents ("everything but speed matches"). One
    WIND_HI, computed across every tile at load, feeds the flat painter,
    the resampler and the colorbar alike."""
    js = _template()
    assert "WIND_HI = 60" in js and js.count("Math.max(WIND_HI") >= 3, (
        "a wind tile is ramping to its own max again")
    assert "tt.spd.hi," not in js.replace("T[wq].spd.hi", ""), (
        "a per-tile ceiling survives somewhere")


def test_the_thickness_dress_rides_the_wire_and_the_viewer_wears_it():
    """The thickness page is the CHART: MSLP isobars in the hgt channel,
    the dashed colored thickness families (with their inline colored
    labels) in tlines, and fb_boxology's band field toggled by
    window.FB_BOX — the panel's Boxology switch, the same opt-in the
    chart's --boxology is. Bands are categorical, so the viewer samples
    them NEAREST, never bilinear."""
    t = _tile([-125, -66, 24, 50], name="CONUS",
              tlines=[{"dam": 540, "color": "#2E7DFF", "lw": 2.0,
                       "pts": [[-100.0, 40.0], [-99.0, 41.0]]}])
    assert t["tlines"][0]["color"] == "#2E7DFF"
    js = _template()
    assert "window.FB_BOX" in js and "FB_BOX_ON" in js
    assert "setLineDash([7, 5])" in js, "the thickness families lost the dash"
    assert "tt.box[byi * tt.nx + bxi]" in js, (
        "the box bands are no longer nearest-sampled")


def test_a_north_first_grid_still_answers(monkeypatch):
    """A tile's extent is written from its grid, so a DESCENDING latitude
    axis (the thermodynamic stack: CAPE, the composites) writes
    [north, south]. `lat < e[2]` with e[2] = 90 rejects every point
    on Earth, so MLCAPE's fill vanished the moment the settled frame asked
    for VALUES instead of blitting a picture, and the hover had been
    answering nothing over the whole planet. The samplers take south/north
    by min/max and count rows from whichever edge row 0 actually is.

    This docstring used to add that the PICTURE path got away with it -- "an
    inverted pair makes drawImage's height negative, which flips the tile
    and lands it right way up by accident". It does not: a browser
    normalizes a negative destination rect, and the world sheet drew all 36
    north-first products mirrored about the equator until 2026-09-18. A
    north-first tile is now turned over once, at the door (southFirst), and
    what the pixels say is test_globe_renderers.py's business -- these are
    the structural pins."""
    lats = np.linspace(90, -90, 19)          # DESCENDING, like the stack
    gx, gy = np.meshgrid(np.linspace(-180, 180, 37), lats)
    t = fb_meso_web.tile(gx, gy, None, None, field=np.full(gx.shape, 1500.0),
                         fmeta={"label": "MLCAPE (J/kg)", "lo": 100, "hi": 5000,
                                "ramp": [[0, 0, 255], [255, 0, 0]]})
    assert t["extent"][2] > t["extent"][3], (
        "the fixture no longer reproduces a north-first tile")
    js = _template()
    for probe in ("function tileS(", "function tileN(", "function tileRow(",
                  "function tileHas("):
        assert probe in js, probe
    assert "e[2] > e[3] ? (tt.ny - 1) - r : r" in js, (
        "the row index no longer flips for a north-first grid")
    assert "Math.min(T[e].ex[2], T[e].ex[3])" in js, (
        "the extent union can go upside-down again")
    # the door: every tile is turned south-first as it is built, AFTER its
    # per-node layers are attached, and on fresh extents (the payload's own
    # array is read again when an env switch rebuilds the stack)
    assert "function southFirst(" in js and "function flipRows(" in js
    assert "southFirst(T[T.length - 1]);" in js, (
        "tiles are no longer normalized at the door -- a north-first product "
        "paints mirrored about the equator on the world sheet")
    door = js[js.index("function southFirst("):js.index("function buildTiles(")]
    for plane in ("tt.spd, tt.u, tt.v, tt.fld", "tt.box,", "tt.boxt,",
                  "tt.pcp,"):
        assert plane in door, "southFirst no longer turns %s over" % plane
    assert "tt.fex = [fe[0], fe[1], fe[3], fe[2]]" in door, (
        "the extent is being swapped in place: the payload's own array is "
        "read again on an env switch, and the second build turns nothing")
    # ...and no blit may lean on a negative height to flip anything
    sheet = js[js.index("function composite()"):js.index("window.FB_SHEET")]
    assert "var tN = tileN(e), tS = tileS(e);" in sheet
    assert "Math.min(yTop, yBot)" not in sheet, (
        "the sheet is treating yBot < yTop as a legitimate tile again")


def test_settled_frames_share_one_renderer_and_the_sheet_is_node_centred():
    """The other two ways the zoom changed the map, pinned structurally
    (test_globe_renderers.py asks a real engine about all of it).

    THE FLOOR. It was 4 px/deg, reasoned off a 1600x900 pane; the docked
    Mesoanalysis pane is 1543x605, whose fitted globe is 3.09 px/deg, so
    the view the page opens on was the world sheet's -- averaged, without
    the thickness page's precip and boxology -- and one wheel notch in a
    different renderer took over. The floor only says "too small to read"
    now. The sheet stands in while the relief's gray array is built, so
    lowering it does not open every page on a frame with no terrain, and a
    picture whose array cannot be built is not retried into a redraw loop.

    THE REGISTRATION. A tile's picture is a pixel per grid NODE; its pixel
    centres belong on the extent's edges. Stretched edge to edge it sat up
    to half a cell off the sampler, and the fill slid when a drag settled.
    Only a rendered-chart tile (a picture with real edges) is still laid
    box to box."""
    js = _template()
    m = re.search(r"var FINE_PPD = ([0-9.]+);", js)
    assert m and float(m.group(1)) <= 2.0, (
        "the value/sheet crossover is back above the docked pane's 3.09 "
        "px/deg: the opening view is the averaged sheet again")
    ortho = js[js.index("function drawOrthoField("):]
    ortho = ortho[:ortho.index("var dragQuality")]
    assert "RELIEF === null && (RELIEF_WAIT ||" in ortho and \
        "RELIEF_DEAD !== RELIEF_IMG" in ortho, (
            "nothing stands in for the sampler while the ground is built")
    assert "if (RELIEF_DEAD === RELIEF_IMG) return;" in js and \
        "RELIEF_DEAD = img;" in js, (
            "a relief whose array cannot be built is retried on every draw")
    sheet = js[js.index("function composite()"):js.index("window.FB_SHEET")]
    assert "var hx = t.nx > 1 ? 0.5 * wT / (t.nx - 1) : 0;" in sheet
    assert "g.drawImage(t.cv, ix, iy, iw, ih);" in sheet
    assert "sg.drawImage(t.cv, ix - dx0, iy - dy0, iw, ih);" in sheet
    assert sheet.count("drawImage(t.cv, xL") == 1, (
        "a DATA tile is being stretched edge to edge across its box again "
        "(only the rendered-chart branch may)")
