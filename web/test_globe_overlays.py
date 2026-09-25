"""The live overlays: the sky and the hazards, over the data globe.

THE RULES THESE PIN.

1. The overlays are NOT the payload. A globe is a model blend on a 45-minute
   rota; satellite is a new frame every ten minutes and a warning is issued
   the moment it is issued. They travel on their own wire and their own
   clock, and a product switch must not take them off the map.

2. Nothing is fetched unless something is switched on. A globe nobody is
   overlaying makes no network requests at all.

3. The mosaic is a MOSAIC, not "whichever bird answered last". Where two
   disks overlap the closer nadir wins, and a mid-publish frame is refused
   rather than blitted as a hole through the Americas.

4. Hazards are GEOMETRY, in wwa_overlay's own colours. The globe and the
   drawn WWA chart must not disagree about what red means.

Three layers of test, the same split test_storm_globe.py uses:
BUILDER (Python, no network), VIEWER (the emitted page under node), PANEL
(the Qt switches, offscreen).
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
import sys
from unittest import mock

# Qt first, at module scope, exactly as test_mapwin does it: the platform
# plugin has to be chosen before frostbyte_gui imports and the QApplication
# has to exist before the first widget. Chosen inside the fixture instead,
# the panel tests SIGABRT rather than fail -- Qt aborts the interpreter when
# it cannot get a platform, which takes the whole session with it.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import matplotlib                                        # noqa: E402
matplotlib.use("Agg")
import numpy as np                                       # noqa: E402
import pytest                                            # noqa: E402

import fb_globe_overlays as GO                           # noqa: E402
import fb_paths                                          # noqa: E402

HERE = _fb_sources.ROOT
HEADLESS = os.path.join(HERE, "gui_web", "fb_headless.js")

_APP = None            # the QApplication, kept alive -- see the panel fixture


# ---------------------------------------------------------------------------
# The builder
# ---------------------------------------------------------------------------
def test_a_sheet_is_sized_by_extent_and_capped():
    """Pixels per degree over the box, and never past the cap however tight
    the box or however greedy the ppd -- a sheet the viewer cannot decode is
    worse than a coarse one."""
    assert GO._sheet_size([-180, 180, -85, 85], 4.0) == (1440, 680)
    w, h = GO._sheet_size([-1, 1, -1, 1], 10000.0)
    assert max(w, h) == GO.MAX_SHEET_PX
    assert w == h                      # the cap must not change the shape


def test_a_source_blits_onto_the_sheets_own_lattice():
    """No resampling: caller and sheet share pixels per degree, so a paste is
    a slice. A satellite disk warped out of the geostationary projection and
    then resampled AGAIN onto a world sheet loses the limb twice."""
    sheet = np.zeros((10, 20, 4), dtype="uint8")
    src = np.full((4, 6, 4), 200, dtype="uint8")
    # sheet: 20 px over 360 deg = 1/18 px per deg; src box picked to land on
    # whole pixels
    GO._wrap_into(sheet, [-180, 180, -90, 90], src, [-108, 0, 18, 90])
    assert (sheet[..., 3] > 0).sum() == 24
    assert sheet[0, 4, 0] == 200 and sheet[3, 9, 0] == 200
    assert sheet[4, 4, 3] == 0         # one row below the source: untouched


def test_a_source_that_runs_past_the_antimeridian_wraps():
    """Himawari's disk reaches 212 E and GOES-18's starts at -208. Both are
    legal requests to the warp (it only ever sees lon minus the sub-satellite
    longitude); the pixels have to come back on the other side of the sheet
    rather than off the end of it."""
    sheet = np.zeros((4, 36, 4), dtype="uint8")
    src = np.full((4, 4, 4), 111, dtype="uint8")
    GO._wrap_into(sheet, [-180, 180, -90, 90], src, [170, 210, -90, 90])
    lit = np.where(sheet[0, :, 3] > 0)[0]
    assert sorted(lit) == [0, 1, 35] or sorted(lit) == [0, 1, 2, 35], lit
    assert sheet[0, 0, 0] == 111       # came round the other side


def test_the_nearer_nadir_wins_where_two_disks_overlap():
    """The seam belongs where the two birds are equally foreshortened. Paint
    order must not decide it: GOES-19 is written FIRST here and still keeps
    the ground it is closer to."""
    ext = [-180, 180, -90, 90]
    sheet = np.zeros((4, 36, 4), dtype="uint8")
    score = np.full((4, 36), 1e9, dtype="float32")
    east = np.full((4, 20, 4), 10, dtype="uint8")     # "goes-19", nadir -75
    west = np.full((4, 20, 4), 20, dtype="uint8")     # "meteosat-0", nadir 0
    box = [-100, 100, -90, 90]
    GO._wrap_into(sheet, ext, east, box, score,
                  GO._nadir_score(box, 20, 4, -75.0))
    GO._wrap_into(sheet, ext, west, box, score,
                  GO._nadir_score(box, 20, 4, 0.0))
    lons = np.linspace(box[0], box[1], 20)
    row = sheet[2, 8:28, 0]            # the source's own columns
    near75 = row[np.argmin(np.abs(lons + 75))]
    near0 = row[np.argmin(np.abs(lons))]
    assert near75 == 10, "the far bird overwrote its neighbour's nadir"
    assert near0 == 20, "the second bird never claimed its own nadir"


def test_a_mid_publish_disk_is_refused():
    """SLIDER writes a timeslot's tiles progressively, and a slot can come
    back with every tile present and some of them half composited -- observed
    2026-09-05 as bands across the disk. On the COUNT plane that reads as
    whole rows of zero, which is not a temperature anyone scans (+57 C)."""
    counts = np.full((40, 40), 120, "uint8")
    ok = np.ones((40, 40), bool)
    assert GO._published(counts, ok)
    torn = counts.copy()
    torn[10:26, :] = 0                 # sixteen dead scan lines
    assert not GO._published(torn, ok)


def test_a_cold_scene_is_not_mistaken_for_a_torn_frame():
    """A count of zero is the artifact; a count of 255 is a -110 C top, which
    is real weather. The test keys on ZERO for exactly that reason -- a disk
    full of deep convection must not be refused."""
    assert GO._published(np.full((40, 40), 255, "uint8"),
                         np.ones((40, 40), bool))


def test_off_disk_pixels_are_not_counted_as_torn():
    """A disk is a circle in a rectangular array; the corners are outside the
    scan and carry no count. Counting those as blank rows would refuse every
    frame."""
    yy, xx = np.mgrid[0:40, 0:40]
    ok = (yy - 20) ** 2 + (xx - 20) ** 2 < 18 ** 2
    counts = np.zeros((40, 40), "uint8")
    counts[ok] = 100
    assert GO._published(counts, ok)


def test_the_cloud_layer_is_transparent_over_a_warm_scene():
    """This is the whole point of the layer. Draped as the full GeoColor
    scene it buried the analysis under a photograph of the ground; read as
    brightness temperature, warm ground is simply not drawn and cold tops
    are solid."""
    ok = np.ones((3, 3), bool)
    warm = np.full((3, 3), GO.CLOUD_CLEAR_C + 5.0)
    cold = np.full((3, 3), GO.CLOUD_SOLID_C - 5.0)
    assert GO._cloud_rgba(warm, ok)[..., 3].max() == 0, "warm ground drew"
    assert GO._cloud_rgba(cold, ok)[..., 3].min() == 255, "a cold top faded"
    # and in between, proportionally
    mid = np.full((3, 3), (GO.CLOUD_CLEAR_C + GO.CLOUD_SOLID_C) / 2.0)
    assert 100 < int(GO._cloud_rgba(mid, ok)[0, 0, 3]) < 155
    # off-disk pixels are not cloud however cold the array says they are
    assert GO._cloud_rgba(cold, np.zeros((3, 3), bool))[..., 3].max() == 0


def test_the_cloud_layer_is_neutral_so_the_analysis_keeps_its_colours():
    """THE MAP GETS ONE COLOUR-CODED QUANTITY, and it is the analysis.

    The layer used to wear sat._goes_ir_wv_cmap('ch 14'), which is a rainbow
    keyed to cloud-top temperature -- laid over a fill that is a rainbow
    keyed to surface temperature. Two scales, two quantities, two units, no
    shared meaning, and the half of the enhancement that is grey vanished
    into the fill besides. Grey is not a downgrade here; it is the thing
    that lets both be read at once."""
    bt_c = np.linspace(30.0, -110.0, 256).reshape(16, 16)
    rgba = GO._cloud_rgba(bt_c, np.ones((16, 16), bool))
    r, g, b = rgba[..., 0], rgba[..., 1], rgba[..., 2]
    assert (r == g).all() and (g == b).all(), "the cloud grew a hue"


def test_cloud_brightness_goes_on_past_where_opacity_runs_out():
    """TWO RAMPS ENDING IN DIFFERENT PLACES, which is what keeps a -70 top
    distinguishable from a -40 one. Opacity is finished at CLOUD_SOLID_C --
    past there you cannot see the ground through it either way -- so if
    brightness stopped there too, every cold top on the map would be one
    flat grey and the layer would have thrown away the half of the signal a
    mesoanalysis is read for."""
    ok = np.ones((1, 1), bool)

    def luma(c):
        return int(GO._cloud_rgba(np.full((1, 1), float(c)), ok)[0, 0, 0])

    def alpha(c):
        return int(GO._cloud_rgba(np.full((1, 1), float(c)), ok)[0, 0, 3])

    assert alpha(GO.CLOUD_SOLID_C) == 255
    assert alpha(GO.CLOUD_SOLID_C - 40) == 255
    assert luma(GO.CLOUD_SOLID_C) < luma(GO.CLOUD_SOLID_C - 20) < \
        luma(GO.CLOUD_WHITE_C)
    assert luma(GO.CLOUD_WHITE_C) == 255                 # ...and it gets there
    assert luma(GO.CLOUD_WHITE_C - 30) == 255            # and stays
    # Never black: the veil sits over a saturated fill, and a dark one reads
    # as a shadow on the analysis rather than as cloud over it.
    assert luma(GO.CLOUD_CLEAR_C) >= int(GO.CLOUD_MIN_LUMA * 255)
    # Thin cloud is lifted off the floor rather than fading linearly into
    # nothing -- the complaint this answers is that it never arrived at all.
    quarter = GO.CLOUD_CLEAR_C + 0.25 * (GO.CLOUD_SOLID_C - GO.CLOUD_CLEAR_C)
    assert alpha(quarter) > 0.25 * 255


def test_a_grey_sheet_ships_as_grey_and_comes_back_the_same_pixels():
    """Three identical colour channels are three copies of one number. The
    cloud sheet is grey by construction now, so it goes on the wire as
    grey+alpha -- which has to be exactly lossless, alpha included, or it is
    a compression trick and not an encoding."""
    import base64
    import io
    from PIL import Image
    bt_c = np.linspace(20.0, -95.0, 32 * 32).reshape(32, 32)
    arr = GO._cloud_rgba(bt_c, np.ones((32, 32), bool))
    b64 = GO._png_b64(arr, gray=True)
    back = np.asarray(Image.open(io.BytesIO(base64.b64decode(b64)))
                      .convert("RGBA"))
    assert (back == arr).all(), "grey+alpha did not round-trip"
    assert len(b64) < len(GO._png_b64(arr)), "and it should be smaller"


def test_the_calibrated_birds_come_from_sector_maps_own_table():
    """Three of the five feeds carry counts. The table is sector_map's, so a
    bird gaining or losing them changes this in one place."""
    import sector_map as SM
    birds = GO._ir_birds()
    assert set(birds) == set(SM._SANDWICH_PARTS)
    assert all(v == SM._SANDWICH_PARTS[k][1] for k, v in birds.items())


def test_the_meteosats_are_asked_for_the_UNSTYLED_layer():
    """sector_map asks GeoServer for MTG's enhanced style so the satellite
    map's Meteosat half matches SLIDER's colouring. This layer wants the
    opposite: a styled raster's luminance is not monotone in temperature,
    and luminance is exactly what the fit reads. Unstyled, GeoServer serves
    the plain grey default."""
    import sector_map as SM
    met = GO._met_ir_birds()
    assert set(met) == set(SM._EUMETVIEW_LAYERS)
    for sid, (layer, step) in met.items():
        assert isinstance(layer, str), f"{sid} kept a style"
        assert step == SM._EUMETVIEW_LAYERS[sid][4]
        want = SM._EUMETVIEW_BY_CODE[sid]["14"][0]
        assert layer == (want[0] if isinstance(want, tuple) else want)


def test_the_luminance_fit_recovers_a_known_ramp():
    """Cold is BRIGHT on a greyscale IR, so the quantiles are paired
    inverted. Given a rendering built from a known line, the fit has to give
    that line back."""
    rng = np.random.default_rng(4)
    bt = rng.uniform(-70.0, 25.0, size=(120, 120))
    luma = (bt - 30.0) / -0.45              # BT = -0.45 * luma + 30
    both = np.ones(bt.shape, bool)
    a, c = GO._fit_luma_to_bt(bt, luma, both)
    assert abs(a + 0.45) < 0.02, a
    assert abs(c - 30.0) < 1.0, c


def test_a_layer_where_warm_is_bright_is_refused():
    """The orientation test, and it CANNOT be done on the fitted slope: the
    quantiles are paired inverted by construction, so a slope comes out
    negative whichever way round the layer really runs. Only the
    correlation over the shared pixels knows -- and without it a styled or
    inverted raster would be drawn upside down, clear air as deep
    convection."""
    rng = np.random.default_rng(5)
    bt = rng.uniform(-70.0, 25.0, size=(120, 120))
    both = np.ones(bt.shape, bool)
    # warm is bright: the wrong way round. The SLOPE still fits negative,
    # which is exactly why the slope is not what decides this.
    warm_bright = (bt + 80.0) * 2.0
    assert np.corrcoef(bt.ravel(), warm_bright.ravel())[0, 1] > 0
    assert GO._fit_luma_to_bt(bt, warm_bright, both) is None


def test_a_frame_of_somewhere_else_is_refused():
    """A stale or wrong-region raster correlates with nothing. Fitting one
    would put a plausible-looking cloud field over ground it never saw."""
    rng = np.random.default_rng(7)
    bt = rng.uniform(-70.0, 25.0, size=(120, 120))
    noise = rng.uniform(0.0, 255.0, size=(120, 120))
    assert GO._fit_luma_to_bt(bt, noise, np.ones(bt.shape, bool)) is None


def test_a_ramp_too_steep_to_be_a_rendering_is_refused():
    """0-255 counts spanning a few kelvin, or a thousand, is not a
    temperature ramp however well it correlates."""
    rng = np.random.default_rng(8)
    bt = rng.uniform(-70.0, 25.0, size=(120, 120))
    both = np.ones(bt.shape, bool)
    assert GO._fit_luma_to_bt(bt, (bt - 30.0) / -0.01, both) is None
    assert GO._fit_luma_to_bt(bt, (bt - 30.0) / -8.0, both) is None


def test_a_fit_is_refused_without_enough_shared_ground():
    """No overlap, no fit -- and no bird, rather than a bird drawn against a
    guess."""
    rng = np.random.default_rng(6)
    bt = rng.uniform(-70.0, 25.0, size=(120, 120))
    luma = (bt - 30.0) / -0.45
    tiny = np.zeros(bt.shape, bool)
    tiny[:10, :10] = True
    assert GO._fit_luma_to_bt(bt, luma, tiny) is None
    # a flat scene has no ramp to fit on
    assert GO._fit_luma_to_bt(np.full((120, 120), -20.0),
                              np.full((120, 120), 100.0),
                              np.ones((120, 120), bool)) is None


def test_the_limb_fades_out_instead_of_ending_in_a_bright_arc():
    """At a grazing view angle the window channel looks through far more
    atmosphere, so the measured temperature falls by tens of kelvin with no
    cloud involved -- and this layer turns temperature into opacity, so the
    outer ring of every disk came back as an orange arc of cloud that is not
    there. Faded, not cut: a hard edge trades a false arc for a real one."""
    lo, hi = GO.LIMB_FADE_DEG
    t = GO._limb_taper(np.array([0.0, lo, (lo + hi) / 2, hi, hi + 10]))
    assert t[0] == 1.0 and t[1] == 1.0
    assert 0.4 < t[2] < 0.6
    assert t[3] == 0.0 and t[4] == 0.0


def test_a_ring_is_thinned_but_keeps_its_shape():
    """0.02 deg is about two kilometres -- finer than the county mesh a zone
    alert is cut from, so a warning box keeps its corners and a county-shaped
    advisory keeps its county."""
    box = [[-84.0, 33.0]] + [[-84.0 + i * 0.001, 33.0] for i in range(1, 400)]
    box += [[-83.6, 33.4], [-84.0, 33.4], [-84.0, 33.0]]
    thin = GO._thin_ring(box)
    assert len(thin) < 12, "a straight run survived as 400 vertices"
    assert thin[0] == (-84.0, 33.0) and thin[-1] == (-84.0, 33.0)
    assert (-83.6, 33.4) in thin, "a real corner was thinned away"


def test_vertices_ship_at_three_decimals():
    """The thinning works to two kilometres, so a fourth decimal is a digit of
    noise on every vertex -- and a fifth of the wire on a national feed."""
    ring = [[-84.123456, 33.987654], [-84.0, 33.0], [-83.0, 33.5],
            [-84.123456, 33.987654]]
    for pt in GO._rings_wire([ring])[0]:
        assert pt == [round(pt[0], 3), round(pt[1], 3)]


def test_tropical_rings_keep_the_coastline_the_base_map_draws():
    """The coastal TC family's seaward edge IS the coastline, and the base
    map draws that at full 10m fidelity. The default 2 km thinning flattens
    every cove into a chord that wanders on and off the island; the tropical
    tolerance keeps the coves, and ships the fourth decimal it takes to
    place them."""
    coast = [[-159.8 + 0.0035 * i, 22.0 + (0.004 if i % 2 else 0.0)]
             for i in range(200)]
    ring = coast + [[-159.0, 21.9], [-159.8, 21.9], coast[0]]
    coarse = GO._thin_ring(ring)
    fine = GO._thin_ring(ring, GO.HAZARD_TOL_TROPICAL_DEG)
    assert len(coarse) < 12, "the default tolerance should flatten the coves"
    assert len(fine) > 150, "the tropical tolerance flattened the coastline"
    wire = GO._rings_wire([ring], GO.HAZARD_TOL_TROPICAL_DEG)[0]
    for pt in wire:
        assert pt == [round(pt[0], 4), round(pt[1], 4)]
    assert any(pt != [round(pt[0], 3), round(pt[1], 3)] for pt in wire), \
        "the fourth decimal never shipped"


def test_the_hazards_wear_wwa_overlays_own_colours():
    """The globe and the drawn WWA chart must not disagree about what red
    means, so the colour is decide_alert_color's and not a table here."""
    import wwa_overlay as W
    feats = [{"geometry": {"type": "Polygon",
                           "coordinates": [[[-84, 33], [-83, 33],
                                            [-83, 34], [-84, 33]]]},
              "properties": {"event": "Tornado Warning", "severity": "Extreme",
                             "headline": "h", "description": "d",
                             "senderName": "NWS Peachtree City GA"}}]
    with mock.patch.object(W, "_fetch_active_features", return_value=feats), \
         mock.patch.object(W, "_build_zone_alerts", return_value=[]), \
         mock.patch.object(W, "fetch_spc_watches", return_value=[]), \
         mock.patch.object(W, "fetch_spc_mcds", return_value=[]), \
         mock.patch.object(W, "fetch_wpc_mpds", return_value=[]), \
         mock.patch.object(W, "fetch_spc_outlook", return_value=[]):
        out = GO.nws([-130, -60, 20, 55])
    assert len(out["alerts"]) == 1
    a = out["alerts"][0]
    assert a["color"] == W.decide_alert_color("Tornado Warning", "Extreme",
                                              "h", "d")
    assert a["tier"] == W.TIER_WARNING
    assert a["stamp"] == W._stamp_text("Tornado Warning")
    assert a["dash"] is False
    assert len(a["rings"]) == 1


def _ts_watch_feat():
    """A Tropical Storm Watch as PHFO ships it: a ~20-vertex courtesy CAP
    polygon attached to an alert whose real geometry is the coastal zone it
    lists."""
    sketch = [[-160.2, 21.8], [-160.05, 21.8], [-160.05, 22.05],
              [-160.2, 22.05], [-160.2, 21.8]]
    return {"geometry": {"type": "Polygon", "coordinates": [sketch]},
            "properties": {"event": "Tropical Storm Watch",
                           "severity": "Moderate", "headline": "h",
                           "description": "d",
                           "senderName": "NWS Honolulu HI",
                           "affectedZones":
                               ["https://api.weather.gov/zones/forecast/HIZ001"]}}


def test_a_coastal_tc_watch_ships_its_zones_not_its_cap_sketch():
    """The attached polygon on a Hurricane / Tropical Storm watch is a
    sketch OF the zones it lists, and the zones' seaward edge is the actual
    coastline. The zone pass claims the alert, and the wire keeps what the
    zone endpoint drew instead of thinning it back into the sketch."""
    import wwa_overlay as W
    dense = [[-160.2 + 0.0035 * i, 21.8 + (0.004 if i % 2 else 0.0)]
             for i in range(40)]
    dense += [[-160.06, 22.05], [-160.2, 22.05], dense[0]]
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat()]), \
         mock.patch.object(W, "_resolve_zone_geoms",
                           return_value={"HIZ001": [dense]}), \
         mock.patch.object(W, "fetch_spc_watches", return_value=[]), \
         mock.patch.object(W, "fetch_spc_mcds", return_value=[]), \
         mock.patch.object(W, "fetch_wpc_mpds", return_value=[]), \
         mock.patch.object(W, "fetch_spc_outlook", return_value=[]):
        out = GO.nws([-180, -60, 5, 75])
    assert len(out["alerts"]) == 1, [a["event"] for a in out["alerts"]]
    a = out["alerts"][0]
    assert a["zone"] is True, "the sketch shipped instead of the zones"
    pts = a["rings"][0]
    assert len(pts) > 30, "the zone coastline was thinned back to a sketch"
    assert any(p != [round(p[0], 3), round(p[1], 3)] for p in pts)


def test_the_cap_sketch_survives_a_dead_zone_endpoint():
    """Deferred does not mean disposable: when the zone geometry cannot be
    had -- the zones unresolved, or the whole zone pass down -- the watch
    falls back to the sketch it arrived with rather than vanishing. And the
    polygon-only callers (fetch_active_alerts) never deferred it at all."""
    import wwa_overlay as W
    ext = [-180, -60, 5, 75]
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat()]), \
         mock.patch.object(W, "_resolve_zone_geoms", return_value={}):
        alerts, _ = W.fetch_alerts(ext)
    assert len(alerts) == 1 and alerts[0]["zone"] is False
    assert len(alerts[0]["rings"][0]) == 5, "not the sketch verbatim"
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat()]), \
         mock.patch.object(W, "_resolve_zone_geoms",
                           side_effect=RuntimeError("api.weather.gov 500s")):
        alerts, _ = W.fetch_alerts(ext)
    assert len(alerts) == 1 and alerts[0]["zone"] is False
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat()]):
        alerts, _ = W.fetch_active_alerts(ext)
    assert len(alerts) == 1, "the light path lost its watch"


# Where wwa_overlay keeps it: under the cache root, not beside the code.
ZONE_CACHE = os.path.join(fb_paths.CACHE_DIR, "nws_zone_geom.json")
KAUAI_WATERS = ("PHZ110", "PHZ111", "PHZ112", "PHZ113")
LIHUE = (-159.37, 21.97)           # on Kauai, inside the marine union's hole
WINDWARD = (-159.6, 22.35)         # off the north shore, genuinely covered


def _kauai_zone_geoms():
    zones = json.load(open(ZONE_CACHE))
    return {z: zones[z] for z in KAUAI_WATERS}


def _marine_tc_feat(zones=KAUAI_WATERS):
    """A marine-only Tropical Storm Watch on the waters around Kauai: no CAP
    polygon, no land zone -- the case a co-issued land watch usually masks."""
    return {"geometry": None,
            "properties": {"event": "Tropical Storm Watch",
                           "severity": "Moderate", "headline": "h",
                           "description": "d",
                           "senderName": "NWS Honolulu HI",
                           "affectedZones": [
                               "https://api.weather.gov/zones/forecast/" + z
                               for z in zones]}}


@pytest.mark.skipif(not os.path.exists(ZONE_CACHE), reason="no zone cache")
def test_a_marine_union_keeps_the_island_it_rings():
    """PHZ110-113 are the waters AROUND Kauai: their union is an annulus and
    the island is its interior ring. _shape_rings used to return exteriors
    only, so a marine-only tropical watch filled the island it explicitly
    does not cover -- masked in the field only because a land watch usually
    rides along."""
    import wwa_overlay as W
    with mock.patch.object(W, "_resolve_zone_geoms",
                           return_value=_kauai_zone_geoms()):
        alerts = W._build_zone_alerts([_marine_tc_feat()], [-161, -158, 21, 23])
    assert len(alerts) == 1
    a = alerts[0]
    assert a["zone"] is True
    assert len(a["holes"]) == len(a["rings"]) == 1
    assert a["holes"][0], "the union's interior ring was dropped"
    # The hole IS the island: Lihue sits inside both rings (so an
    # exteriors-only consumer would paint it), the windward water point
    # inside the exterior alone. Per-ring tests, because a compound path's
    # own contains_point cannot see holes (see _poly_path).
    from matplotlib.path import Path
    ext, hs = a["rings"][0], a["holes"][0]
    assert Path(ext).contains_point(LIHUE)
    assert any(Path(h).contains_point(LIHUE) for h in hs), \
        "Lihue painted as covered"
    assert Path(ext).contains_point(WINDWARD)
    assert not any(Path(h).contains_point(WINDWARD) for h in hs)


def test_a_single_zones_own_interior_ring_survives_the_union():
    """Niihau's case: a hole does not always EMERGE from a union -- PHZ112
    carries the island as an interior ring of its own one polygon, and the
    flat-era cache dropped it before the union ever ran. With the cache
    holding full ring sets ([[exterior, hole, ...], ...]), one zone alone
    is enough to keep its island."""
    import wwa_overlay as W
    ext = [[-160.9, 21.5], [-159.9, 21.5], [-159.9, 22.3], [-160.9, 22.3],
           [-160.9, 21.5]]
    islet = [[-160.3, 21.8], [-160.1, 21.8], [-160.1, 22.0], [-160.3, 22.0],
             [-160.3, 21.8]]
    with mock.patch.object(W, "_resolve_zone_geoms",
                           return_value={"PHZ112": [[ext, islet]]}):
        alerts = W._build_zone_alerts([_marine_tc_feat(("PHZ112",))],
                                      [-161, -158, 21, 23])
    assert len(alerts) == 1
    a = alerts[0]
    assert len(a["holes"]) == len(a["rings"]) == 1
    assert a["holes"][0], "the zone's own interior ring was dropped"
    from matplotlib.path import Path
    centre = (-160.2, 21.9)
    assert Path(a["rings"][0]).contains_point(centre)
    assert any(Path(h).contains_point(centre) for h in a["holes"][0]), \
        "the islet painted as covered"
    assert not any(Path(h).contains_point((-160.6, 21.7))
                   for h in a["holes"][0])


def test_the_zone_cache_upgrades_flat_entries_and_keeps_them_on_failure(
        monkeypatch, tmp_path):
    """A flat-era cache entry is stale, not gone: its interior rings were
    dropped at fetch time and only the endpoint still knows them, so the
    resolver re-asks the next time an alert actually needs the zone and
    rewrites the entry with its full ring sets. An upgraded entry is a
    plain hit thereafter. And when the endpoint will not answer, the flat
    entry stands -- crude geometry beats a zone missing from a live
    warning."""
    import wwa_overlay as W
    flat_ring = [[-160.9, 21.5], [-159.9, 21.5], [-159.9, 22.3],
                 [-160.9, 22.3], [-160.9, 21.5]]
    islet = [[-160.3, 21.8], [-160.1, 21.8], [-160.1, 22.0],
             [-160.3, 22.0], [-160.3, 21.8]]
    cfile = tmp_path / "zones.json"
    cfile.write_text(json.dumps({"PHZ112": [flat_ring]}))
    monkeypatch.setattr(W, "_ZONE_CACHE_FILE", str(cfile))
    monkeypatch.setattr(W, "_zone_cache", None)
    ok = mock.Mock(status_code=200)
    ok.json.return_value = {"geometry": {"type": "Polygon",
                                         "coordinates": [flat_ring, islet]}}
    with mock.patch.object(W.requests, "get", return_value=ok) as g:
        geoms = W._resolve_zone_geoms(["PHZ112"])
    assert g.called, "a flat-era entry did not count as a miss"
    assert geoms["PHZ112"] == [[flat_ring, islet]]
    assert json.loads(cfile.read_text())["PHZ112"] == [[flat_ring, islet]], \
        "the upgrade never reached the disk"
    monkeypatch.setattr(W, "_zone_cache", None)
    with mock.patch.object(W.requests, "get", return_value=ok) as again:
        W._resolve_zone_geoms(["PHZ112"])
    assert not again.called, "an upgraded entry was re-asked"
    cfile.write_text(json.dumps({"PHZ112": [flat_ring]}))
    monkeypatch.setattr(W, "_zone_cache", None)
    with mock.patch.object(W.requests, "get",
                           side_effect=RuntimeError("api.weather.gov 500s")):
        geoms = W._resolve_zone_geoms(["PHZ112"])
    assert geoms["PHZ112"] == [flat_ring], "the failed refetch ate the entry"
    assert W._zone_polys(geoms["PHZ112"]) == [[flat_ring]], \
        "the fallback lost the zone"


def test_the_fill_path_holds_its_hole_whatever_the_winding():
    """matplotlib backends fill by the nonzero rule, under which a hole
    wound the SAME way as its exterior fills right back in -- and a
    compound path's contains_point cannot see holes at all, so the only
    honest check is the RENDER. _poly_path must enforce opposite winding
    however the rings arrive: GeoJSON promises RFC 7946 orientation and
    the feeds do not keep it, and shapely promises nothing at all."""
    import wwa_overlay as W
    import matplotlib.pyplot as plt
    from matplotlib.patches import PathPatch
    sq = [[0, 0], [10, 0], [10, 10], [0, 10], [0, 0]]
    hole = [[4, 4], [6, 4], [6, 6], [4, 6], [4, 4]]
    for h in (hole, hole[::-1]):
        for ext in (sq, sq[::-1]):
            path = W._poly_path(ext, [h])
            fig = plt.figure(figsize=(2, 2), dpi=50, facecolor="white")
            try:
                ax = fig.add_axes([0, 0, 1, 1])
                ax.set_xlim(0, 10); ax.set_ylim(0, 10); ax.axis("off")
                ax.add_patch(PathPatch(path, facecolor="black",
                                       edgecolor="none"))
                fig.canvas.draw()
                buf = np.asarray(fig.canvas.buffer_rgba())
                mid = buf[buf.shape[0] // 2, buf.shape[1] // 2, 0]
                body = buf[buf.shape[0] // 2, int(buf.shape[1] * 0.15), 0]
                assert mid == 255, "the hole filled back in"
                assert body == 0, "the polygon itself did not fill"
            finally:
                plt.close(fig)
    assert W._poly_path(sq[:2]) is None, "a degenerate exterior must not fill"


@pytest.mark.skipif(not os.path.exists(ZONE_CACHE), reason="no zone cache")
def test_the_drawn_chart_leaves_the_island_unpainted():
    """The pixels themselves: draw_alerts over Kauai with the annular marine
    watch, and the island's middle stays paper-white while the windward
    waters wear the fill. Census of the render, not of the intent."""
    import wwa_overlay as W
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    with mock.patch.object(W, "_resolve_zone_geoms",
                           return_value=_kauai_zone_geoms()):
        alerts = W._build_zone_alerts([_marine_tc_feat()], [-161, -158, 21, 23])
    fig = plt.figure(figsize=(4, 3), dpi=100, facecolor="white")
    try:
        ax = fig.add_axes([0, 0, 1, 1], projection=ccrs.PlateCarree())
        ax.set_extent([-160.9, -158.3, 21.1, 22.9], crs=ccrs.PlateCarree())
        ax.patch.set_facecolor("white")
        assert W.draw_alerts(ax, alerts, legend=False, label_warnings=False) == 1
        fig.canvas.draw()
        buf = np.asarray(fig.canvas.buffer_rgba())

        def px(lon, lat):
            x, y = ax.transData.transform((lon, lat))
            return buf[buf.shape[0] - 1 - int(round(y)), int(round(x)), :3]

        island = px(-159.5, 22.05)      # mid-island, clear of the coast rim
        water = px(*WINDWARD)
        assert (island.astype(int) > 246).all(), island
        assert (water.astype(int) < 246).any(), water
    finally:
        plt.close(fig)


def test_the_wire_ships_the_hole_with_its_ring():
    """fb_globe_overlays hands the browser the interior rings ALIGNED with
    their exteriors -- and only when there are any, because ~250 alerts on
    the national wire must not pay bytes for stacks of empty lists."""
    import wwa_overlay as W
    annulus = {"event": "Gale Warning", "color": "#DDA0DD",
               "severity": "Moderate", "id": "x", "headline": "h",
               "office": "PHFO", "zone": True, "rank": 5,
               "rings": [[[-160.0, 21.0], [-158.5, 21.0], [-158.5, 23.0],
                          [-160.0, 23.0], [-160.0, 21.0]]],
               "holes": [[[[-159.7, 21.8], [-159.2, 21.8], [-159.2, 22.3],
                           [-159.7, 22.3], [-159.7, 21.8]]]]}
    plain = dict(annulus, id="y", holes=[[]],
                 rings=[[[-100.0, 30.0], [-99.0, 30.0], [-99.0, 31.0],
                         [-100.0, 31.0], [-100.0, 30.0]]])
    with mock.patch.object(W, "fetch_alerts",
                           return_value=([annulus, plain], "20:42 UTC")), \
         mock.patch.object(W, "fetch_spc_watches", return_value=[]), \
         mock.patch.object(W, "fetch_spc_mcds", return_value=[]), \
         mock.patch.object(W, "fetch_wpc_mpds", return_value=[]), \
         mock.patch.object(W, "fetch_spc_outlook", return_value=[]):
        out = GO.nws([-180, -60, 5, 75])
    got = {a["id"]: a for a in out["alerts"]}
    assert set(got) == {"x", "y"}
    assert len(got["x"]["holes"]) == len(got["x"]["rings"]) == 1
    assert len(got["x"]["holes"][0]) == 1
    assert len(got["x"]["holes"][0][0]) >= 4
    assert "holes" not in got["y"], "an empty hole list shipped"


def test_a_world_ask_narrows_the_hazards_to_the_nws(monkeypatch):
    """The alert feeds are US products. A global overlay must not hand the
    whole planet to fetch_alerts and filter 250 alerts against the Indian
    Ocean -- it asks about the ground the NWS actually issues over."""
    import wwa_overlay as W
    seen = {}

    def _fetch(extent, **kw):
        seen["extent"] = list(extent)
        return [], "00:00 UTC"

    monkeypatch.setattr(W, "fetch_alerts", _fetch)
    monkeypatch.setattr(W, "fetch_spc_watches", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_mcds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_wpc_mpds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_outlook", lambda *a, **k: [])
    out = GO.nws(GO.WORLD_EXTENT)
    assert seen["extent"][1] <= -60, seen["extent"]
    assert out["extent"] == [round(v, 3) for v in seen["extent"]]


def test_one_feed_failing_does_not_take_the_others_with_it():
    """Three hazard layers beat none. A dead SPC feed is an empty watch list,
    not a dead overlay."""
    import wwa_overlay as W
    with mock.patch.object(W, "fetch_alerts",
                           return_value=([], "00:00 UTC")), \
         mock.patch.object(W, "fetch_spc_watches",
                           side_effect=RuntimeError("IEM down")), \
         mock.patch.object(W, "fetch_spc_mcds", return_value=[]), \
         mock.patch.object(W, "fetch_wpc_mpds", return_value=[]), \
         mock.patch.object(W, "fetch_spc_outlook",
                           side_effect=RuntimeError("SPC down")):
        out = GO.nws([-130, -60, 20, 55])
    assert out["watches"] == [] and out["valid"] == "00:00 UTC"
    assert out["outlooks"] == [], "a dead outlook feed took the list with it"


def _otlk_feat(label, ring, fill=None, label2=None, valid="202609061200"):
    return {"geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"LABEL": label,
                           **({"LABEL2": label2} if label2 else {}),
                           **({"fill": fill} if fill else {}),
                           "VALID": valid, "EXPIRE": "202609071200"}}


def test_the_outlook_ships_sorted_in_spcs_own_colours(monkeypatch):
    """The .lyr feed is layered -- each category still contains the higher
    ones -- so the wire's whole contract with the viewer is ORDER: low risk
    to high per day, painted as given. The feed's own fill hex wins over the
    fallback table, LABEL2 over the table's long name, and the sig-file
    style placeholder features (a LABEL no category owns) never ship."""
    import wwa_overlay as W
    sq = [[-100, 30], [-95, 30], [-95, 35], [-100, 35], [-100, 30]]
    inner = [[-99, 31], [-96, 31], [-96, 34], [-99, 34], [-99, 31]]

    def _otlk(day, **kw):
        if day == 1:      # arrives high-first to prove the sort is ours
            return [_otlk_feat("SLGT", inner, fill="#FFE066",
                               label2="Slight Risk"),
                    _otlk_feat("TSTM", sq, fill="#C1E9C1"),
                    _otlk_feat("", sq), _otlk_feat("SIGN", sq)]
        if day == 2:
            return [_otlk_feat("MRGL", sq, valid="202609071200")]
        return []
    monkeypatch.setattr(W, "fetch_alerts", lambda *a, **k: ([], "00:00 UTC"))
    monkeypatch.setattr(W, "fetch_spc_watches", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_mcds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_wpc_mpds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_outlook", _otlk)
    out = GO.nws([-130, -60, 20, 55])
    assert [(o["day"], o["cat"]) for o in out["outlooks"]] == \
        [(1, "TSTM"), (1, "SLGT"), (2, "MRGL")]
    tstm, slgt, mrgl = out["outlooks"]
    assert slgt["color"] == "#FFE066" and slgt["label"] == "Slight Risk"
    assert slgt["rank"] == 3 and tstm["rank"] == 1
    # the feature that arrived bare wears the fallback table's fill and name
    assert mrgl["color"] == W.OUTLOOK_CATS["MRGL"][1]
    assert mrgl["label"] == W.OUTLOOK_CATS["MRGL"][0]
    assert tstm["valid"] == "12Z 6 Sep" and mrgl["valid"] == "12Z 7 Sep"


def test_an_outlook_off_the_map_stays_off_the_wire(monkeypatch):
    """A Europe globe has no business carrying the CONUS outlook."""
    import wwa_overlay as W
    sq = [[-100, 30], [-95, 30], [-95, 35], [-100, 35], [-100, 30]]
    monkeypatch.setattr(W, "fetch_alerts", lambda *a, **k: ([], "00:00 UTC"))
    monkeypatch.setattr(W, "fetch_spc_watches", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_mcds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_wpc_mpds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_outlook",
                        lambda day, **kw: [_otlk_feat("TSTM", sq)]
                        if day == 1 else [])
    out = GO.nws([-20, 40, 35, 65])
    assert out["outlooks"] == []


def test_a_discussion_carries_its_document_id(monkeypatch):
    """The polygon is how you find an MD; the product id is how you READ it
    (wwa_overlay.fetch_nws_text). Both ride the wire together, with the
    SPC's watch odds -- and a record without them ships without them rather
    than shipping empty keys."""
    import wwa_overlay as W
    ring = [[-100, 30], [-95, 30], [-95, 35], [-100, 35], [-100, 30]]
    feats = [{"geometry": {"type": "Polygon", "coordinates": [ring]},
              "properties": {"num": 2197, "concerning":
                             "SEVERE POTENTIAL...WATCH POSSIBLE",
                             "product_id": "202609021251-KWNS-ACUS11-SWOMCD",
                             "watch_confidence": 40.0}},
             {"geometry": {"type": "Polygon", "coordinates": [ring]},
              "properties": {"num": 2198}}]
    monkeypatch.setattr(W, "fetch_alerts", lambda *a, **k: ([], "00:00 UTC"))
    monkeypatch.setattr(W, "fetch_spc_watches", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_mcds", lambda *a, **k: feats)
    monkeypatch.setattr(W, "fetch_wpc_mpds", lambda *a, **k: [])
    monkeypatch.setattr(W, "fetch_spc_outlook", lambda *a, **k: [])
    out = GO.nws([-130, -60, 20, 55])
    assert len(out["mcds"]) == 2
    full, bare = out["mcds"]
    assert full["pid"] == "202609021251-KWNS-ACUS11-SWOMCD"
    assert full["conf"] == 40
    assert "pid" not in bare and "conf" not in bare


def test_a_fine_sheet_inherits_the_worlds_fit_where_it_cannot_make_one():
    """A fit describes the bird's RENDERING, not the box. A tight view over
    central Europe has no calibrated bird inside it to fit against, and
    without inheritance the Meteosats would drop out of the fine sheet --
    which the viewer would then read as clear sky over the ground someone
    zoomed in to look at."""
    seen = {}

    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None):
        seen.setdefault("fits", []).append(fits)
        w, h = GO._sheet_size(extent, ppd)
        return (np.zeros((h, w, 4), "uint8"), ["goes-19"], ["00:00 UTC"],
                {"meteosat-0deg": (-0.4, 30.0)}, np.ones((h, w), "float32"))

    with mock.patch.object(GO, "_cloud_mosaic", _mosaic):
        out = GO.satellite(focus=[10, 40, 40, 60])
    # The world sheet plus the focus PYRAMID's tiles (the focus is a
    # lattice of tiles now, not one bespoke sheet -- see _focus_pyramid),
    # and every one of those passes has to inherit the fit.
    assert len(out["sheets"]) >= 2
    assert seen["fits"][0] is None, "the world pass was handed a fit"
    assert len(seen["fits"]) > 1, "no focus pass ran at all"
    assert all(f == {"meteosat-0deg": (-0.4, 30.0)}
               for f in seen["fits"][1:]), \
        "a focus tile was built without the world's fit"


def test_a_fine_sheet_missing_a_bird_is_dropped_rather_than_drawn():
    """The viewer takes the smallest covering sheet's answer as FINAL,
    transparent included -- which is what makes a mosaic authoritative over
    its own ground. The other edge of that: ground a fine sheet never looked
    at reads as CLEAR SKY, not as unknown. So a fine sheet that lost a bird
    is dropped; the coarse one is already correct there, and losing
    sharpness beats erasing the weather."""
    calls = []

    def _mosaic(extent, ppd, max_tiles=12, birds=None, fits=None):
        w, h = GO._sheet_size(extent, ppd)
        cov = np.ones((h, w), "float32")
        calls.append(ppd)
        if len(calls) > 1:              # the focus pass: half the ground
            cov[:, w // 2:] = 0.0
        return (np.zeros((h, w, 4), "uint8"), ["goes-19"], ["00:00 UTC"],
                {}, cov)

    with mock.patch.object(GO, "_cloud_mosaic", _mosaic):
        out = GO.satellite(focus=[-100, -80, 30, 45])
    assert len(out["sheets"]) == 1, "a half-blind fine sheet was shipped"


def test_a_focus_box_is_clipped_and_refused_when_it_is_not_worth_a_sheet():
    """A focus sheet exists to be crisp where the reader is looking. A frame
    most of a planet wide is not that -- the world sheet already reads at
    that scale, and the fine one would be four times the pixels for the same
    picture."""
    ext = [-180.0, 180.0, -85.0, 85.0]
    assert GO._clip_focus([-100, -80, 30, 45], ext) == [-100, -80, 30, 45]
    # clipped to the extent it must sit inside
    assert GO._clip_focus([-100, -80, 30, 95], ext) == [-100, -80, 30, 85]
    # too wide to be worth a second sheet
    assert GO._clip_focus([-160, 160, -40, 40], ext) is None
    # not a box at all
    assert GO._clip_focus([-100, -100, 30, 45], ext) is None
    assert GO._clip_focus(None, ext) is None
    assert GO._clip_focus(["x", 1, 2, 3], ext) is None


def test_a_layer_not_asked_for_is_absent_and_a_failed_one_is_none():
    """Two different facts. The viewer draws no switch for the first and a
    dead switch for the second, and it can only do that if the bundle keeps
    them apart."""
    with mock.patch.object(GO, "radar", side_effect=RuntimeError("no mosaic")):
        b = GO.bundle(want=("radar",))
    assert "sat" not in b and "nws" not in b
    assert b["radar"] is None
    assert b["built"].endswith("Z")


def test_radar_wears_the_rendered_products_colortable(monkeypatch):
    """RainViewer ships its own palette and MRMS ships the suite's. Decoding
    back to dBZ and re-colouring through radar_mrms.colorize_field is what
    keeps one sheet from being two colortables -- and keeps a 50 dBZ core the
    same red here as on the PNG beside it."""
    import radar_mrms as RM
    import radar_world as RW
    calls = {"colorize": 0}
    real = RM.colorize_field

    def _spy(sub, product=RM.DEFAULT_PRODUCT):
        calls["colorize"] += 1
        return real(sub, product)

    monkeypatch.setattr(RM, "colorize_field", _spy)
    monkeypatch.setattr(RW, "fetch_manifest", lambda *a, **k: {
        "host": "h", "radar": {"past": [{"path": "/p", "time": 0}]}})
    lon = np.linspace(-100, -90, 20)
    lat = np.linspace(30, 40, 20)
    dbz = np.full((20, 20), 55.0)
    monkeypatch.setattr(RW, "fetch_frame_grid",
                        lambda *a, **k: (lon, lat, dbz))
    monkeypatch.setattr(RW, "_pick_zoom", lambda *a, **k: 3)
    got = GO._rainviewer_sheet([-100, -90, 30, 40], 4.0)
    assert calls["colorize"] == 1
    arr = got[0]
    assert (arr[..., 3] > 0).all()
    # the same bytes the drawn product would give that dBZ
    want = real(np.array([[55.0]]))[0, 0]
    assert list(arr[10, 10]) == list(want)


def test_an_empty_radar_sheet_is_an_answer_not_a_failure(monkeypatch):
    """Nothing raining anywhere is a real answer, and for MRMS it is a
    load-bearing one: an empty mosaic sheet is the mosaic saying CLEAR over
    its own ground, which is what stops RainViewer's estimate showing through
    where MRMS is not raining. So an empty sheet still ships."""
    monkeypatch.setattr(GO, "_rainviewer_sheet",
                        lambda *a, **k: (np.zeros((8, 8, 4), "uint8"),
                                         [-100, -90, 30, 40], "00:00 UTC"))
    monkeypatch.setattr(GO, "_mrms_sheets",
                        lambda *a, **k: [(np.zeros((8, 8, 4), "uint8"),
                                          [-98, -92, 32, 38], "00:01 UTC",
                                          "MRMS CONUS")])
    out = GO.radar([-100, -90, 30, 40])
    assert out is not None and len(out["sheets"]) == 2
    assert all(sh["img"] for sh in out["sheets"]), "an empty sheet was dropped"
    assert out["sheets"][1]["source"] == "MRMS CONUS"


def test_the_mosaics_ship_on_their_own_boxes_not_the_world_grid(monkeypatch):
    """Folded into the world sheet, MRMS was resampled from 1 km to 12 km
    cells AND its clear air stayed transparent, so RainViewer's blocks showed
    through the mosaic. As its own sheet on its own box it is the complete
    answer over its own ground."""
    monkeypatch.setattr(GO, "_rainviewer_sheet",
                        lambda *a, **k: (np.zeros((16, 16, 4), "uint8"),
                                         [-180, 180, -60, 72], "00:00 UTC"))
    fine = np.zeros((240, 240, 4), "uint8")
    fine[100:110, 100:110] = (253, 0, 0, 255)
    monkeypatch.setattr(GO, "_mrms_sheets",
                        lambda *a, **k: [(fine, [-105, -95, 30, 40],
                                          "00:01 UTC", "MRMS CONUS")])
    out = GO.radar()
    world, mosaic = out["sheets"]
    assert world["extent"][1] - world["extent"][0] > 300
    assert mosaic["extent"] == [-105.0, -95.0, 30.0, 40.0]
    # and the mosaic is far finer per degree than the world sheet
    assert 240 / 10.0 > 16 / 360.0 * 20


def test_a_mosaic_ships_whole_not_clipped_to_the_view(monkeypatch):
    """Narrowing the mosaics to the box in view saved pixels and put a
    rectangular seam across the middle of CONUS -- MRMS inside it,
    RainViewer's blocks outside -- that moved every time the map was panned.
    A whole domain at this resolution is a couple of hundred kilobytes,
    which is cheaper than a boundary that is not a real one."""
    asked = []

    class _RM:
        MRMS_DOMAIN_BOUNDS = (("", (-130.0, -60.0, 20.0, 55.0)),
                              ("GUAM", (140.0, 150.0, 9.0, 18.0)))

        @staticmethod
        def panel_frames(box, **kw):
            asked.append([round(v, 1) for v in box])
            return []

    monkeypatch.setitem(sys.modules, "radar_mrms", _RM)
    GO._mrms_sheets([-180, 180, -85, 85], 24.0)
    assert asked == [[-130.0, -60.0, 20.0, 55.0],
                     [140.0, 150.0, 9.0, 18.0]], asked


def test_a_mosaic_outside_the_asked_extent_is_skipped(monkeypatch):
    """A globe of Europe has no business decoding the Guam mosaic."""
    asked = []

    class _RM:
        MRMS_DOMAIN_BOUNDS = (("", (-130.0, -60.0, 20.0, 55.0)),
                              ("GUAM", (140.0, 150.0, 9.0, 18.0)))

        @staticmethod
        def panel_frames(box, **kw):
            asked.append(list(box))
            return []

    monkeypatch.setitem(sys.modules, "radar_mrms", _RM)
    GO._mrms_sheets([-20, 40, 35, 65], 24.0)
    assert asked == []


def test_a_quantized_sheet_keeps_its_transparency():
    """The radar sheet is palette-quantized (fifteen colours and a lot of
    nothing). Straight P-mode conversion of an RGBA image drops alpha to
    black, which would paint a black world under the echoes."""
    from PIL import Image
    import base64
    import io
    a = np.zeros((16, 16, 4), dtype="uint8")
    a[4:8, 4:8] = (253, 0, 0, 255)
    b64 = GO._png_b64(a, quantize=True)
    back = np.asarray(Image.open(io.BytesIO(base64.b64decode(b64)))
                      .convert("RGBA"))
    assert back[0, 0, 3] == 0, "the clear ground came back opaque"
    assert back[5, 5, 3] == 255 and back[5, 5, 0] > 200


# ---------------------------------------------------------------------------
# The viewer, censused under node
# ---------------------------------------------------------------------------
def _node():
    return shutil.which("node") or shutil.which("nodejs")


@pytest.fixture(scope="module")
def page(tmp_path_factory):
    """A plain mesoanalysis page -- one global wind tile, no storms."""
    import fb_meso_web
    lon = np.arange(-180, 180, 4.0)
    lat = np.arange(-80, 80, 4.0)
    gx, gy = np.meshgrid(lon, lat)
    u = 20 + 30 * np.cos(np.radians(gy * 2))
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="Global",
                         source="fixture", step_deg=4.0)
    out = tmp_path_factory.mktemp("ov")
    return fb_meso_web.emit(str(out), "ov", [t],
                            meta={"title": "Overlay fixture",
                                  "source": "fixture", "valid": "05 Sep 20Z"})


@pytest.fixture(scope="module")
def regional(tmp_path_factory):
    """A SECTOR page over the Carolinas. Regional rather than global on
    purpose: a payload narrower than 300 degrees opens flat and fitted, which
    is the only way a test gets past the zoom gates -- the chips' and the
    road net's -- without driving a scroll wheel through the harness. The box
    holds every hazard in BUNDLE below."""
    import fb_meso_web
    lon = np.arange(-88, -74, 0.5)
    lat = np.arange(29, 41, 0.5)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 20.0)
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="East",
                         source="fixture", step_deg=0.5)
    out = tmp_path_factory.mktemp("ovr")
    return fb_meso_web.emit(str(out), "ovr", [t],
                            meta={"title": "Sector fixture",
                                  "source": "fixture", "valid": "05 Sep 20Z"})


def _ring(cx, cy, s):
    return [[cx - s, cy - s], [cx + s, cy - s], [cx + s, cy + s],
            [cx - s, cy + s], [cx - s, cy - s]]


BUNDLE = {
    "built": "2026-09-05T20:44:00Z",
    "sat": {"label": "Cloud tops (IR window)", "valid": "20:20 UTC",
            "source": "SLIDER",
            "sheets": [{"img": "AAAA", "extent": [-180, 180, -85, 85],
                        "valid": "20:20 UTC", "source": "world"}]},
    "radar": {"label": "Base reflectivity", "valid": "20:44 UTC",
              "source": "MRMS",
              "sheets": [{"img": "BBBB", "extent": [-180, 180, -85, 85],
                          "valid": "20:44 UTC", "source": "RainViewer"},
                         {"img": "CCCC", "extent": [-105, -70, 25, 50],
                          "valid": "20:44 UTC", "source": "MRMS CONUS"}]},
    "nws": {"valid": "20:42 UTC", "extent": [-180, -60, 5, 75],
            "alerts": [
                {"event": "Tornado Warning", "color": "#FF0000",
                 "tier": "warning", "stamp": "TO.W", "dash": False,
                 "office": "KFFC", "id": "KFFC TO.W #1", "headline": "h",
                 "rings": [_ring(-84, 33, 0.5)]},
                {"event": "Heat Advisory", "color": "#FF7E00",
                 "tier": "advisory", "stamp": "", "dash": False,
                 "office": "KMHX", "id": "KMHX HT.Y #1", "headline": "h",
                 "rings": [_ring(-77, 35, 2.0)]}],
            "watches": [{"number": "657", "label": "Severe Thunderstorm Watch",
                         "color": "#FFFF00", "is_pds": False,
                         "rings": [_ring(-80, 34, 3.0)]}],
            "mcds": [{"num": "1900", "label": "MD 1900", "color": "#B026FF",
                      "concerning": "SEVERE POTENTIAL...WATCH POSSIBLE",
                      "conf": 40, "pid": "202609052000-KWNS-ACUS11-SWOMCD",
                      "rings": [_ring(-84.5, 37.5, 1.0)]}],
            "mpds": [],
            # layered and pre-sorted low risk to high, the wire's contract
            "outlooks": [
                {"day": 1, "cat": "TSTM", "label": "General Thunderstorms",
                 "color": "#C1E9C1", "rank": 1, "valid": "12Z 5 Sep",
                 "rings": [_ring(-81, 34, 4.0)]},
                {"day": 1, "cat": "SLGT", "label": "Slight Risk",
                 "color": "#FFE066", "rank": 3, "valid": "12Z 5 Sep",
                 "rings": [_ring(-81, 34, 1.5)]},
                {"day": 2, "cat": "MRGL", "label": "Marginal Risk",
                 "color": "#66A366", "rank": 2, "valid": "12Z 6 Sep",
                 "rings": [_ring(-80, 33, 2.0)]}]},
}


def _run(page, script, width=1280, height=800):
    """Run `script` against the emitted page with the viewer loaded as `r`.
    Prints JSON; returns it."""
    node = _node()
    if node is None:
        pytest.skip("node not installed")
    harness = """
    const H = require(%s);
    const fs = require('fs');
    // The relief and the overlay sheets are data: URIs decoded through an
    // Image. The harness has no decoder, so the stub reports a size and
    // fires onload SYNCHRONOUSLY -- the run is one straight-line call and
    // an async onload would land after the assertions.
    global.Image = function () {
      var self = this;
      this.onload = null; this.onerror = null;
      this.width = 1440; this.height = 680;
      Object.defineProperty(this, 'src', {set: function () {
        if (self.onload) self.onload();
      }});
    };
    const r = H.run(fs.readFileSync(%s, 'utf8'),
                    {width: %d, height: %d});
    const BUNDLE = %s;
    function reset() { r.el('cv')._ctx.ops.length = 0; }
    function ops() { return r.ops('cv'); }
    function strokes(color) {
      return ops().filter(o => o.op === 'stroke' && o.stroke === color).length;
    }
    function fills(re) {
      return ops().filter(o => o.op === 'fill' && re.test(String(o.fill))).length;
    }
    function texts() {
      return ops().filter(o => o.op === 'fillText').map(o => String(o.args[0]));
    }
    function rack() {
      var m = r.el('lay').innerHTML.match(/data-k="([a-z]+)"/g) || [];
      return m.map(x => x.slice(8, -1));
    }
    function dead() {
      var m = r.el('lay').innerHTML.match(
                /class="dead"[^>]*data-k="([a-z]+)"/g) || [];
      return m.map(x => x.match(/data-k="([a-z]+)"/)[1]);
    }
    %s
    """ % (json.dumps(HEADLESS), json.dumps(str(page)), width, height,
           json.dumps(BUNDLE), script)
    res = subprocess.run([node, "-e", harness], capture_output=True, text=True,
                         timeout=180)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_the_rack_opens_on_a_mesoanalysis_page(page):
    """It used to belong to the storm globe alone. The live overlays are the
    first thing a field page ever had to switch, so the rack opens for them
    -- and for the two things the page can switch with no bundle at all."""
    got = _run(page, """
      const before = rack();
      r.window.FB_OVERLAY(BUNDLE);
      console.log(JSON.stringify({before: before, after: rack()}));
    """)
    assert "fill" in got["before"] and "roads" in got["before"]
    # `flow` is the animated-wind layer (2026-09-20), in the MAP group with
    # the other decisions about what is drawn over the ground. It is here
    # because this fixture's tile carries u/v; a page without wind has no
    # such row at all, which test_globe_flow.py pins from the other side.
    assert got["after"] == ["fill", "roads", "cities", "flow",
                            "sat", "radar", "wwa", "spcww", "disc", "otlk"]


def test_the_fill_has_a_weight_and_it_lives_under_its_switch(page):
    """The fill is not on or off only: the reader wants the field AND the
    borders under it, and how much of each is a matter of degree. So the
    rack carries a slider -- a `data-r` row, not a `data-k` switch, so the
    census above does not count it as a layer -- and it unfolds under the
    Field fill switch only while that is on (the SPC day rung's rule)."""
    got = _run(page, """
      function slider() {
        var m = r.el('lay').innerHTML.match(/data-r="fillA"[^>]*>[^]*?value="([0-9]+)"/);
        return m ? parseInt(m[1], 10) : null;
      }
      const shown = slider();
      r.window.FB_LAYER('fillA', 0.6);
      // the live row follows through the input's value PROPERTY (syncRack),
      // which this harness's stored-not-parsed innerHTML cannot show; the
      // markup is read again below, after the fill toggle rebuilds the rack
      const ly = r.window.FB_LAYER().fillA;
      r.window.FB_LAYER('fill', false);
      const folded = slider();
      r.window.FB_LAYER('fill', true);
      const back = slider();
      // clamped and snapped: the wheel and the drag land on the same rungs
      r.window.FB_LAYER('fillA', 0.007);
      const floor = r.window.FB_LAYER().fillA;
      r.window.FB_LAYER('fillA', 3);
      const ceil = r.window.FB_LAYER().fillA;
      r.window.FB_LAYER('fillA', 'nonsense');
      const still = r.window.FB_LAYER().fillA;
      console.log(JSON.stringify({shown, ly, folded, back, floor, ceil, still}));
    """)
    assert got["shown"] == 100, "the slider opens at the chart's own weight"
    assert got["ly"] == 0.6
    assert got["folded"] is None, "a slider for a fill switched off is rack noise"
    assert got["back"] == 60, "the weight was forgotten when the fill came back"
    assert got["floor"] == 0.1 and got["ceil"] == 1
    assert got["still"] == 1, "a non-number moved the weight"


def test_a_thinner_fill_paints_the_sheet_thinner(page):
    """The world sheet (composite) is what the sphere samples at world scale
    and on every drag frame. Every tile lands on it at the chart's own
    alpha times the slider -- the settled zoomed frame blends the same way
    by value (fieldRGBA) -- so the slider moves the picture up there too,
    rather than only once the reader zooms in far enough for the value
    path. Read off the sheet's own recorder: the tile blit's alpha."""
    got = _run(page, """
      function tileAlpha() {
        // the sheet is an offscreen canvas rebuilt per fill weight; its
        // last blit is the tile, laid down after the ground under it
        var c = r.window.FB_SHEET();
        var blits = c._ctx.ops.filter(o => o.op === 'drawImage');
        return blits.length ? blits[blits.length - 1].alpha : null;
      }
      r.window.FB_LAYER('fillA', 1);
      const full = tileAlpha();
      r.window.FB_LAYER('fillA', 0.5);
      const half = tileAlpha();
      console.log(JSON.stringify({full, half}));
    """)
    assert got["full"] is not None and got["half"] is not None
    assert abs(got["half"] - got["full"] / 2) < 1e-6, got


@pytest.fixture(scope="module")
def inset_page(tmp_path_factory):
    """A world tile with a REGIONAL INSET over it -- the CONUS-and-Europe
    shape every upper-air product ships, and the only shape in which the
    sheet has to composite one tile on top of another."""
    import fb_meso_web
    lon = np.arange(-180, 180, 4.0)
    lat = np.arange(-80, 80, 4.0)
    gx, gy = np.meshgrid(lon, lat)
    u = 20 + 30 * np.cos(np.radians(gy * 2))
    world = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="Global",
                             source="fixture", step_deg=4.0)
    ix, iy = np.meshgrid(np.arange(-125, -66, 0.5), np.arange(20, 50, 0.5))
    iu = np.full(ix.shape, 40.0)
    inset = fb_meso_web.tile(ix, iy, iu, np.zeros_like(iu), name="CONUS",
                             source="fixture", step_deg=0.5)
    out = tmp_path_factory.mktemp("ovi")
    return fb_meso_web.emit(str(out), "ovi", [world, inset],
                            meta={"title": "Inset fixture",
                                  "source": "fixture", "valid": "05 Sep 20Z"})


def test_an_inset_lands_on_the_sheet_without_wiping_the_tile_under_it(
        inset_page):
    """An inset's edges are FEATHERED -- featherTile eats their alpha so the
    handoff blends the way the engine's own model blend does -- so the sheet
    must not repaint the ground under one. A bg+relief rect inside the
    inset's box wipes the world tile out of exactly the band the feather
    exists to show it through, and that is the pale frame that was drawn
    around CONUS and around Europe on the sphere and on every drag frame
    while the value-sampled frame (fieldRGBA, which falls through to the
    tile BENEATH) never had one.

    So: the ground is laid ONCE, under the world tile, and the inset
    arrives as a single finished image at full alpha with its own ground
    mixed into its colour at 1 - the fill's alpha -- fieldRGBA's own
    arithmetic, and not (1 - alpha times the feather), which is the same
    frame again a shade fainter."""
    got = _run(inset_page, """
      // every canvas the sheet build mints, so the inset's own scratch can
      // be read back -- the viewer keeps no handle on it
      const made = [];
      const ce = r.doc.createElement;
      r.doc.createElement = function (tag) {
        const el = ce.call(r.doc, tag);
        if (String(tag).toLowerCase() === 'canvas') made.push(el);
        return el;
      };
      r.window.FB_LAYER('fillA', 0.5);       // forces a fresh sheet
      const sheet = r.window.FB_SHEET()._ctx.ops;
      const grounds = sheet.filter(o => o.op === 'fillRect').length;
      const blits = sheet.filter(o => o.op === 'drawImage');
      const scratch = made.map(el => el._ctx && el._ctx.ops)
                          .filter(o => o && o.some(x => x.op === 'drawImage'));
      const last = scratch[scratch.length - 1] || [];
      console.log(JSON.stringify({
        grounds: grounds,
        tiles: blits.length,
        world: blits.length ? blits[0].alpha : null,
        inset: blits.length ? blits[blits.length - 1].alpha : null,
        scratch: last.filter(o => o.op === 'drawImage').map(o => o.alpha)}));
    """)
    assert got["grounds"] == 1, \
        "the ground was painted again inside the inset's own box"
    assert got["tiles"] == 2, got
    assert abs(got["world"] - 0.36) < 1e-6, \
        "the world tile lost the chart's alpha (0.72) times the slider"
    assert got["inset"] == 1, \
        "the inset is a finished image: its alpha rides its own pixels"
    assert got["scratch"] == [1, pytest.approx(0.64)], \
        "the inset's scratch is the tile at full weight, then the ground " \
        "at 1 - the fill's alpha"


def test_the_world_names_its_cities(page):
    """Natural Earth's populated places ride the bake and the page names
    them, thinned by NE's own rank as the frame widens: a world view names
    the megacities and the capitals and not the county seats. A switch on
    the rack takes them off."""
    got = _run(page, """
      reset(); r.window.FB_DRAW();
      const named = texts();
      reset(); r.window.FB_LAYER('cities', false);
      const off = texts();
      console.log(JSON.stringify({named, off}));
    """)
    html = open(page, encoding="utf-8").read()
    i = html.index("var CITIES = ") + len("var CITIES = ")
    rows = json.loads(html[i:html.index("</script>", i)].strip().rstrip(";"))
    assert len(rows) > 7000, "the populated places did not ride the bake"
    assert rows[0][0] == "Tokyo" and rows[0][3] == 0, \
        "the list is not sorted rank-first, biggest-first"
    # the globe opens facing home: Tokyo is on the far side, London is not
    assert "New York" in got["named"] and "London" in got["named"]
    assert "Tokyo" not in got["named"], "a city on the far side of the planet"
    # a rank-7 town has no place on a world view
    assert "Tallahassee" not in got["named"]
    assert "New York" not in got["off"] and "London" not in got["off"]


def test_the_road_net_ships_in_two_tiers(regional):
    """The trunk tier alone left most of the planet bare: 'Major Highway'
    is a class Natural Earth assigned mostly in North America and Europe.
    The rest of the net ships as a second layer, held to a tighter zoom
    and drawn a weight lighter, under the trunks."""
    html = open(regional, encoding="utf-8").read()
    assert "var ROADS2 = [[" in html, "the second tier is not on the page"
    i = html.index("var ROADS2 = ") + len("var ROADS2 = ")
    n2 = html[i:html.index("</script>", i)].count("],[")
    j = html.index("var ROADS = ") + len("var ROADS = ")
    n1 = html[j:html.index("var ROADS2", j)].count("],[")
    assert n2 > n1 > 5000, (n1, n2)
    assert 'strokeLines("ROADS2", ROADS2' in html and "vspan < 12" in html,         "the second tier lost its tighter zoom gate"


def test_a_layer_that_failed_upstream_gets_a_dead_row(page):
    """'The mosaics are down' and 'you have not switched radar on' are
    different facts. A missing row and a struck-through one say so."""
    got = _run(page, """
      r.window.FB_OVERLAY({sat: BUNDLE.sat, radar: null});
      console.log(JSON.stringify({rows: rack(), dead: dead(),
                                  state: r.window.FB_OVERLAY_STATE()}));
    """)
    assert "radar" in got["dead"] and "sat" not in got["dead"]
    assert "wwa" not in got["rows"], "a layer nobody asked for grew a switch"
    assert got["state"] == {"sat": "20:20 UTC", "radar": "dead", "nws": "off",
                            "sfc": "off"}


def test_the_hazards_draw_in_their_own_colours_and_stop_when_switched_off(page):
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      reset(); r.window.FB_LAYER('wwa', true);
      const on = {warn: strokes('#FF0000'), adv: strokes('#FF7E00'),
                  fill: fills(/rgba\\(255,0,0/)};
      reset(); r.window.FB_LAYER('wwa', false);
      const off = {warn: strokes('#FF0000'), adv: strokes('#FF7E00')};
      console.log(JSON.stringify({on: on, off: off}));
    """)
    assert got["on"]["warn"] == 1 and got["on"]["adv"] == 1
    assert got["on"]["fill"] >= 1, "the polygon drew an outline with no fill"
    assert got["off"] == {"warn": 0, "adv": 0}


def test_the_three_hazard_families_switch_separately(page):
    """One panel switch, three map layers. A reader who wants the watch
    boxes without 250 advisories under them has to be able to say so."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      reset();
      r.window.FB_LAYER('spcww', true);
      const ww = {watch: strokes('#FFFF00'), md: strokes('#B026FF'),
                  warn: strokes('#FF0000')};
      reset();
      r.window.FB_LAYER('spcww', false); r.window.FB_LAYER('disc', true);
      const md = {watch: strokes('#FFFF00'), md: strokes('#B026FF')};
      console.log(JSON.stringify({ww: ww, md: md}));
    """)
    assert got["ww"] == {"watch": 1, "md": 0, "warn": 0}
    assert got["md"] == {"watch": 0, "md": 1}


def test_the_panels_re_arm_does_not_argue_with_the_rack(page):
    """The panel re-pushes its layer flags after every bundle refresh and
    payload swap -- it cannot tell a swap from a fresh page. Its own
    contract says a rack choice is not argued with, and the soft push is
    how: it yields to a key the reader has set from the rack (the outlook
    kept re-ticking itself on every overlay refresh without this), still
    arms an untouched key in full, and a HARD push -- a real panel gesture
    -- supersedes the rack's word and clears its mark."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('otlk', true, true);   // arming a fresh page
      const armed = r.window.FB_LAYER().otlk;
      r.window.FB_RACK('otlk', false);         // the reader unticks on the map
      r.window.FB_LAYER('otlk', true, true);   // the rota re-arms
      const held = r.window.FB_LAYER().otlk;
      r.window.FB_LAYER('wwa', true, true);    // an untouched key still arms
      const wwa = r.window.FB_LAYER().wwa;
      r.window.FB_LAYER('otlk', true);         // a real panel gesture wins...
      const hard = r.window.FB_LAYER().otlk;
      r.window.FB_LAYER('otlk', false, true);  // ...and clears the mark
      const cleared = r.window.FB_LAYER().otlk;
      r.window.FB_LAYER('wwa', false); r.window.FB_LAYER('otlk', false);
      console.log(JSON.stringify({armed: armed, held: held, wwa: wwa,
                                  hard: hard, cleared: cleared}));
    """)
    assert got["armed"] is True, "a soft push failed to arm a fresh page"
    assert got["held"] is False, "the re-arm re-ticked what the reader unticked"
    assert got["wwa"] is True
    assert got["hard"] is True
    assert got["cleared"] is False, "the hard push left the rack's mark behind"


def test_the_outlook_paints_one_day_layered_low_to_high(page):
    """The wire arrives sorted low risk to high and the viewer paints in
    list order, so the Slight fill lands ON the General-thunder fill --
    SPC's ladder by paint order alone. Only the day on the rung draws:
    today's Slight and tomorrow's Marginal on one map would be two
    forecasts wearing one legend."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      reset(); r.window.FB_LAYER('otlk', true);
      const d1 = {tstm: strokes('#C1E9C1'), slgt: strokes('#FFE066'),
                  mrgl: strokes('#66A366')};
      const order = ops().filter(o => o.op === 'stroke' &&
                                 ['#C1E9C1', '#FFE066'].indexOf(o.stroke) >= 0)
                         .map(o => o.stroke);
      reset(); r.window.FB_LAYER('otlkday', '2');
      const d2 = {tstm: strokes('#C1E9C1'), mrgl: strokes('#66A366')};
      reset(); r.window.FB_LAYER('otlk', false);
      const off = {tstm: strokes('#C1E9C1'), mrgl: strokes('#66A366')};
      console.log(JSON.stringify({d1: d1, order: order, d2: d2, off: off}));
    """)
    assert got["d1"] == {"tstm": 1, "slgt": 1, "mrgl": 0}
    assert got["order"] == ["#C1E9C1", "#FFE066"], \
        "the Slight band went under the General-thunder fill"
    assert got["d2"] == {"tstm": 0, "mrgl": 1}
    assert got["off"] == {"tstm": 0, "mrgl": 0}


def test_the_day_rung_unfolds_only_while_the_outlook_is_on(page):
    """Three radios under a switched-off layer would be rack noise about
    nothing -- and a day the SPC has drawn nothing on gets a dead rung, not
    a click that silently paints nothing."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      const closed = rack().filter(k => k === 'otlkday').length;
      r.window.FB_LAYER('otlk', true);
      const open = rack().filter(k => k === 'otlkday').length;
      const deadDays = (r.el('lay').innerHTML.match(
          /class="dead"[^>]*data-k="otlkday"[^>]*data-v="([0-9])"/g) || [])
          .map(x => x.match(/data-v="([0-9])"/)[1]);
      r.window.FB_LAYER('otlk', false);
      console.log(JSON.stringify({closed: closed, open: open,
                                  deadDays: deadDays,
                                  reclosed: rack()
                                    .filter(k => k === 'otlkday').length}));
    """)
    assert got["closed"] == 0 and got["open"] == 3 and got["reclosed"] == 0
    assert got["deadDays"] == ["3"], "the empty Day 3 grew a live rung"


def test_the_hover_names_the_outlook_band_and_the_days_stay_apart(page):
    """The nested bands sort themselves out by the smallest-span rule (the
    Slight ring sits inside the General-thunder ring and wins there), and
    the day not on display stays out of the readout however live its
    geometry is."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('otlk', true);
      const slgt = r.window.FB_HAZARD_AT(-81, 34);
      const tstm = r.window.FB_HAZARD_AT(-84, 31);
      r.window.FB_LAYER('otlkday', '2');
      const d2 = r.window.FB_HAZARD_AT(-80, 33);
      const d1gone = r.window.FB_HAZARD_AT(-84, 31);
      r.window.FB_LAYER('otlk', false);
      console.log(JSON.stringify({slgt: slgt, tstm: tstm, d2: d2,
                                  d1gone: d1gone}));
    """)
    assert got["slgt"] == "Slight Risk  ·  SPC Day 1 outlook"
    assert got["tstm"] and got["tstm"].startswith("General Thunderstorms")
    assert got["d2"] == "Marginal Risk  ·  SPC Day 2 outlook"
    assert got["d1gone"] is None, "yesterday's rung still answers the hover"


def test_the_hover_says_what_a_discussion_is_concerning(page):
    """An MD is hovered to learn what it is ABOUT, and the feed says so in
    one line plus the SPC's own watch odds. Both ride the readout."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('disc', true);
      console.log(JSON.stringify({md: r.window.FB_HAZARD_AT(-84.5, 37.5)}));
    """)
    assert got["md"] == ("SPC MD 1900  ·  SEVERE POTENTIAL..."
                        "WATCH POSSIBLE (40%)")


def test_a_right_click_inside_a_discussion_hands_over_its_identity(regional):
    """The point menu offers "read MD 1900", and everything the launcher
    needs to fetch and title the document rides the detail -- gated on the
    layer switch, because a menu entry for geometry nobody can see answers
    a question the map never asked."""
    got = _run(regional, """
      r.window.FB_OVERLAY(BUNDLE);
      const cv = r.el('cv');
      function detailAt(lon, lat) {
        let hit = null;
        outer:
        for (var y = 20; y < 780; y += 7) {
          for (var x = 20; x < 1260; x += 7) {
            cv.dispatch('contextmenu', {clientX: x, clientY: y,
                                        preventDefault: function () {}});
            const d = r.window.FB_TAKE_DETAIL();
            if (d && Math.abs(d.lon - lon) < 0.4 &&
                Math.abs(d.lat - lat) < 0.4) { hit = d; break outer; }
          }
        }
        return hit;
      }
      r.window.FB_LAYER('disc', true);
      const on = detailAt(-84.5, 37.5);
      r.window.FB_LAYER('disc', false);
      const off = detailAt(-84.5, 37.5);
      console.log(JSON.stringify({on: on && on.mds || null,
                                  off: (off && off.mds) || null}));
    """)
    assert got["on"] and len(got["on"]) == 1
    md = got["on"][0]
    assert md["k"] == "md" and md["num"] == "1900"
    assert md["pid"] == "202609052000-KWNS-ACUS11-SWOMCD"
    assert md["conf"] == 40
    assert "WATCH POSSIBLE" in md["concerning"]
    assert got["off"] is None, "a hidden layer still fed the menu"


def test_a_world_frame_does_not_tag_the_boxes(page):
    """Eight numbers scattered over a hemisphere are eight labels nobody can
    read. The chips are zoom-gated; this is the half of that rule that says
    they stay off."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('spcww', true); r.window.FB_LAYER('disc', true);
      reset(); r.window.FB_LAYER('disc', true);
      console.log(JSON.stringify({texts: texts()}));
    """)
    assert not [t for t in got["texts"] if t.startswith(("WW ", "MD "))]


def test_a_sector_view_tags_a_watch_by_its_number(regional):
    """'WW 657' is what the chart stamps, what the county-based SV.A alerts
    inside it carry as their ETN, and what a forecaster says out loud. The
    hazard TYPE is what the colour and the hover are for -- printed on the
    box it is a sentence where a number belongs."""
    got = _run(regional, """
      r.window.FB_OVERLAY(BUNDLE);
      reset();
      r.window.FB_LAYER('spcww', true); r.window.FB_LAYER('disc', true);
      console.log(JSON.stringify({texts: texts()}));
    """)
    assert "WW 657" in got["texts"], got["texts"][:20]
    assert "MD 1900" in got["texts"], got["texts"][:20]
    assert not [t for t in got["texts"] if t.startswith("Severe Thunder")]


def test_two_boxes_on_the_same_weather_do_not_stack_their_numbers(regional):
    """An MD is written about the storms a watch was issued for, so their
    centroids land within a chip's width of each other and the numbers smear
    into each other. Same problem wwa_overlay._is_clear solves on the drawn
    charts, and the same answer."""
    got = _run(regional, """
      const B = JSON.parse(JSON.stringify(BUNDLE));
      // an MD drawn on the watch's own ground
      B.nws.mcds = [{num: '1900', label: 'MD 1900', color: '#B026FF',
                     rings: B.nws.watches[0].rings}];
      r.window.FB_OVERLAY(B);
      r.window.FB_LAYER('spcww', true); r.window.FB_LAYER('disc', true);
      // Both on, THEN one clean frame: a census taken across the two
      // switch-on frames would count the first one's chips as well, so
      // FB_DRAW paints a frame of its own to count.
      reset(); r.window.FB_DRAW();
      const spots = ops().filter(o => o.op === 'fillText' &&
                                 /^(WW|MD) /.test(String(o.args[0])));
      console.log(JSON.stringify({n: spots.length,
                                  ys: spots.map(o => Math.round(o.args[2]))}));
    """)
    assert got["n"] == 2, "one of the two chips vanished"
    assert abs(got["ys"][0] - got["ys"][1]) >= 12, got["ys"]


def test_roads_draw_at_a_sector_and_not_at_world_scale(page, regional):
    """At synoptic scale a road layer is a bright mesh over the field you
    opened the map to read -- which is the panel's own reason for shipping
    the switch off. The viewer holds it off by zoom on top of that, so the
    one switch means "when it is worth drawing" at either end.

    White over black, the charts' own treatment: a road has to survive both
    a dark ocean and a bright fill."""
    tight = _run(regional, """
      reset(); r.window.FB_LAYER('roads', true);
      console.log(JSON.stringify({white: strokes('rgba(255,255,255,.82)'),
                                  black: strokes('rgba(0,0,0,.75)')}));
    """)
    assert tight["white"] == 1 and tight["black"] == 1
    wide = _run(page, """
      reset(); r.window.FB_LAYER('roads', true);
      console.log(JSON.stringify({white: strokes('rgba(255,255,255,.82)')}));
    """)
    assert wide["white"] == 0, "a world frame drew the whole road net"


def test_the_smallest_sheet_covering_a_pixel_is_the_one_consulted(page):
    """The rule the whole layout turns on. MRMS's clear air is transparent,
    so composited into one world sheet it let RainViewer's blocks show
    THROUGH the mosaic everywhere it was not raining -- and the result was
    neither product. Reading the smallest covering sheet first is what makes
    a mosaic the complete answer over its own ground, echo and clear alike."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('radar', true);
      const sh = r.window.FB_OVERLAY_SHEETS();
      console.log(JSON.stringify({
        radar: sh.radar.map(x => x.extent),
        sat: sh.sat.map(x => x.extent)}));
    """)
    # finest first: the CONUS mosaic before the worldwide composite
    assert got["radar"][0] == [-105, -70, 25, 50]
    assert got["radar"][1] == [-180, 180, -85, 85]
    assert got["sat"] == [], "a layer switched off still built its sheets"


def test_a_layer_switched_off_reads_no_sheets(page):
    """Building the pixel buffers for a layer nobody is looking at is tens
    of megabytes of getImageData for nothing."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      const off = r.window.FB_OVERLAY_SHEETS();
      r.window.FB_LAYER('sat', true);
      const on = r.window.FB_OVERLAY_SHEETS();
      console.log(JSON.stringify({off: off.sat.length, on: on.sat.length}));
    """)
    assert got == {"off": 0, "on": 1}


def test_the_geography_is_culled_and_stridden(page):
    """A million baked vertices used to go through the projection on every
    frame -- COAST alone is 387,000, stroked twice -- and a world frame
    measured 129 ms of line work before the field was drawn at all. Culling
    whole polylines and striding the rest took the census from 516,000 path
    ops to 81,000 with nothing visibly different.

    Bounded on BOTH sides: a viewer that drew nothing would also score
    well."""
    got = _run(page, """
      reset(); r.window.FB_DRAW();
      const path = ops().filter(o => o.op === 'moveTo' || o.op === 'lineTo');
      console.log(JSON.stringify({n: path.length}));
    """)
    assert got["n"] > 5000, "the geography stopped drawing"
    # 220,000 since 2026-09-21. geoTol (87115aa) thins by distance -- a vertex
    # goes only within 0.30 px of the last one kept -- so a five-vertex state
    # keeps its corners, and the world frame went from 114,634 points to
    # 205,106. Accepted on purpose: that is the SETTLED frame, drawn once when
    # the globe stops; motion frames thin at 1.5 px, and 87115aa measured the
    # frame time unchanged. Past this, loosen geoTol rather than the number.
    assert got["n"] < 220000, f"the world frame projected {got['n']} points"


def test_a_sector_view_does_not_project_the_whole_planet(regional):
    """The point of the bounding cap. A view of the Carolinas turns on MORE
    layers than a world one -- states, counties, lakes, rivers -- and must
    still touch far fewer vertices, because every polyline outside the box
    is rejected before a single point of it is projected."""
    got = _run(regional, """
      reset(); r.window.FB_LAYER('roads', true);
      const path = ops().filter(o => o.op === 'moveTo' || o.op === 'lineTo');
      console.log(JSON.stringify({n: path.length}));
    """)
    assert got["n"] > 1000, "the geography stopped drawing"
    assert got["n"] < 150000, f"a sector view projected {got['n']} points"


def test_a_layer_still_reads_as_present_after_it_is_prepared(regional):
    """geoPrep hands the source array back to the collector once it holds
    the typed copy -- which is most of why the heap fell from 314 MB to
    117. The catch it introduced: the rack asked 'did roads ship?' by
    testing ROADS.length, and after the first frame that is zero. The Roads
    row vanished the moment the map drew itself."""
    got = _run(regional, """
      const before = rack();
      r.window.FB_LAYER('roads', true);     /* a frame; geoPrep runs */
      r.window.FB_OVERLAY(BUNDLE);          /* rebuilds the rack */
      console.log(JSON.stringify({before: before, after: rack()}));
    """)
    assert "roads" in got["before"]
    assert "roads" in got["after"], "the Roads row vanished once it drew"


def test_a_product_swap_does_not_take_the_overlays_off_the_map(page):
    """The panel swaps payloads to change product and to land an auto-
    refresh. The weather over Kansas does not depend on which level you are
    looking at, and clearing OV there is how the satellite used to vanish
    every 45 minutes."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('wwa', true);
      r.window.FB_LAYER('sat', true);
      const before = r.window.FB_OVERLAY_STATE();
      const fresh = JSON.parse(JSON.stringify(r.FB.payload('fb-data')));
      fresh.meta.title = 'Another product';
      r.window.FB_LOAD(fresh);
      // FB_LAYER with no key reads state without repainting, so the census
      // below needs a frame of its own: FB_DRAW paints one.
      reset(); r.window.FB_DRAW();
      console.log(JSON.stringify({
        before: before, after: r.window.FB_OVERLAY_STATE(),
        layers: {wwa: r.window.FB_LAYER().wwa, sat: r.window.FB_LAYER().sat},
        stillDrawn: strokes('#FF0000')}));
    """)
    assert got["after"] == got["before"]
    assert got["layers"] == {"wwa": True, "sat": True}
    assert got["stillDrawn"] == 1


def test_a_baked_bundle_installs_itself(page):
    """A globe saved with what it was showing carries the imagery in the
    file. Without this the page would open blank where it had been draped."""
    got = _run(page, """
      const p = JSON.parse(JSON.stringify(r.FB.payload('fb-data')));
      p.overlays = BUNDLE;
      r.window.FB_LOAD(p);
      console.log(JSON.stringify({state: r.window.FB_OVERLAY_STATE(),
                                  rows: rack()}));
    """)
    assert got["state"]["nws"] == "20:42 UTC"
    assert "wwa" in got["rows"]


def test_a_baked_bundle_opens_on_the_layers_it_was_saved_with(page):
    """A saved globe of a warned squall line that opens with the warnings
    switched off is not the map that was saved. `on` is the complete list of
    true flags, so it sets the FALSE ones too -- a page saved with the field
    fill off has to open that way, or the imagery it was saved for is buried
    under a rainbow."""
    got = _run(page, """
      const p = JSON.parse(JSON.stringify(r.FB.payload('fb-data')));
      p.overlays = Object.assign({}, BUNDLE, {on: ['sat', 'wwa', 'otlk'],
                                              otlkday: 2, fillA: 0.45});
      r.window.FB_LOAD(p);
      reset(); r.window.FB_DRAW();
      console.log(JSON.stringify({ly: r.window.FB_LAYER(),
                                  warn: strokes('#FF0000'),
                                  d2: strokes('#66A366')}));
    """)
    assert got["ly"]["sat"] is True and got["ly"]["wwa"] is True
    assert got["ly"]["radar"] is False and got["ly"]["spcww"] is False
    assert got["ly"]["fill"] is False, "the saved fill state was ignored"
    assert got["ly"]["fillA"] == 0.45, "the saved fill weight was ignored"
    assert got["warn"] == 1
    # The outlook DAY is a value among flags: a globe saved showing
    # tomorrow's outlook must not open showing today's, and the flag
    # restore must not flatten the day into a boolean.
    assert got["ly"]["otlk"] is True and got["ly"]["otlkday"] == 2
    assert got["d2"] == 1, "the saved Day 2 band did not draw"


def test_the_key_line_says_how_old_each_live_layer_is(page):
    """The analysis in the header and the imagery over it are different
    clocks. A map showing both without saying so invites the reader to read
    one time off the other. Only the layers actually ON are stamped."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      const off = r.el('keys').innerHTML;
      r.window.FB_LAYER('sat', true);
      const sat = r.el('keys').innerHTML;
      r.window.FB_LAYER('wwa', true);
      console.log(JSON.stringify({off: off.indexOf('20:20') >= 0,
                                  sat: sat.indexOf('satellite 20:20') >= 0,
                                  nws: r.el('keys').innerHTML
                                        .indexOf('NWS 20:42') >= 0}));
    """)
    assert got == {"off": False, "sat": True, "nws": True}


def test_the_fill_switch_takes_the_colorbar_with_it(page):
    """Two fills cannot be read at once, so the imagery needs the product's
    colour out of the way. A ladder of colours nothing on the map is wearing
    is not a legend."""
    got = _run(page, """
      reset(); r.window.FB_DRAW();
      const on = ops().filter(o => o.op === 'fillText')
                      .map(o => String(o.args[0])).join('|');
      reset(); r.window.FB_LAYER('fill', false);
      const off = ops().filter(o => o.op === 'fillText')
                       .map(o => String(o.args[0])).join('|');
      console.log(JSON.stringify({on: on.indexOf('Wind Speed') >= 0,
                                  off: off.indexOf('Wind Speed') >= 0}));
    """)
    assert got == {"on": True, "off": False}


def test_the_hover_names_the_hazard_under_the_cursor(page):
    """And the SMALLEST one: a Tornado Warning sits inside a Severe
    Thunderstorm Watch, and the tighter box is the one being pointed at."""
    got = _run(page, """
      r.window.FB_OVERLAY(BUNDLE);
      r.window.FB_LAYER('wwa', true); r.window.FB_LAYER('spcww', true);
      // straight at the warning, which is inside the watch box
      console.log(JSON.stringify({
        warn: r.window.FB_HAZARD_AT ? r.window.FB_HAZARD_AT(-84, 33) : null,
        watchOnly: r.window.FB_HAZARD_AT
                   ? r.window.FB_HAZARD_AT(-80.5, 34.5) : null,
        nowhere: r.window.FB_HAZARD_AT
                 ? r.window.FB_HAZARD_AT(20, 50) : null}));
    """)
    assert got["warn"] and got["warn"].startswith("Tornado Warning")
    assert got["watchOnly"] and "WW 657" in got["watchOnly"]
    assert got["nowhere"] is None


def test_the_globe_leaves_the_island_out_of_an_annular_alert(page):
    """Both consumers of a hole, in the viewer itself: the canvas fill rides
    the interior ring in the SAME path (one evenodd fill, so the island
    stays bare), and the hover refuses to name the alert inside its own
    hole while still naming it over the water."""
    got = _run(page, """
      var B2 = JSON.parse(JSON.stringify(BUNDLE));
      B2.nws.alerts = [{event: "Gale Warning", color: "#DDA0DD",
                        tier: "warning", stamp: "", dash: false,
                        office: "PHFO", id: "PHFO GL.W #1", headline: "h",
                        rings: [[[-86, 31], [-82, 31], [-82, 35],
                                 [-86, 35], [-86, 31]]],
                        holes: [[[[-84.5, 32.5], [-83.5, 32.5], [-83.5, 33.5],
                                  [-84.5, 33.5], [-84.5, 32.5]]]]}];
      r.window.FB_OVERLAY(B2);
      reset();
      r.window.FB_LAYER('wwa', true);
      var ev = ops().filter(o => o.op === 'fill' &&
                            o.args[0] === 'evenodd').length;
      console.log(JSON.stringify({
        island: r.window.FB_HAZARD_AT(-84, 33),
        water: r.window.FB_HAZARD_AT(-85.5, 34.5),
        evenodd: ev}));
    """)
    assert got["island"] is None, "the hover names the alert inside its hole"
    assert got["water"] and got["water"].startswith("Gale Warning")
    assert got["evenodd"] >= 1, "the hole did not ride the fill path"


# ---------------------------------------------------------------------------
# The panel
# ---------------------------------------------------------------------------
@pytest.fixture(autouse=True)
def started(monkeypatch):
    """Every QProcess this module might start, RECORDED rather than run.

    Autouse and not opt-in, because the thing being recorded is a live
    network fetch: flipping an overlay switch asks the launcher to look now
    (globe_overlay_wake), and a panel test that leaves a switch on would
    otherwise spawn a real satellite mosaic build out of the test suite --
    and leave the subprocess running past the assertion that finished with
    it.
    """
    from PyQt6.QtCore import QProcess
    seen = []
    monkeypatch.setattr(QProcess, "start",
                        lambda self, *a: seen.append(tuple(a)))
    return seen


@pytest.fixture(scope="module")
def panel():
    """One MesoPanel on a real launcher. Built once -- the launcher costs
    seconds -- and rendering stubbed out, the same bargain test_mapwin's own
    fixtures make."""
    global _APP
    from PyQt6.QtWidgets import QApplication
    import fb_mapwin
    import frostbyte_gui
    # HELD, not just created. A QApplication whose only Python reference is
    # a discarded expression is collected the moment the line ends, sip
    # deletes the C++ object under it, and the next widget aborts the
    # interpreter inside QMainWindow.__init__ -- a core dump, not a failure,
    # so it takes the whole session with it. test_mapwin keeps its own at
    # module scope for the same reason.
    _APP = QApplication.instance() or QApplication(["frostbyte-tests"])
    own = frostbyte_gui.WeatherLauncherApp()
    p = fb_mapwin.MesoPanel(own, own._mapwin_script, lambda *a: None)
    p._render = lambda *a, **k: None
    p._paint = lambda page: None
    return p


def test_every_overlay_switch_opens_off(panel):
    """Each is a live network fetch on a short rota. A switch that starts on
    is a switch that fetches for someone who never asked."""
    assert panel.overlay_wanted() == ()
    for name in ("globe_sat", "globe_radar", "globe_nws", "globe_sfc"):
        assert not getattr(panel, name).isChecked(), name


def test_the_panel_names_what_it_wants_in_the_builders_order(panel):
    panel.globe_nws.setChecked(True)
    panel.globe_sat.setChecked(True)
    try:
        assert panel.overlay_wanted() == ("sat", "nws")
        assert set(panel.overlay_wanted()) <= set(GO.WANTS)
    finally:
        panel.globe_nws.setChecked(False)
        panel.globe_sat.setChecked(False)


@pytest.fixture
def sent(panel, monkeypatch):
    """Every line of JS the panel hands the viewer, recorded.

    Through monkeypatch, and taking the optional callback: the panel is
    module-scoped, so a stub left behind is a stub the next test inherits --
    and a one-argument one broke globe_view_box, which asks the page a
    question and wants the answer back."""
    seen = []

    def _run(js, cb=None):
        seen.append(js)
        if cb is not None:
            cb(None)
        return True

    monkeypatch.setattr(panel, "_run_js", _run)
    return seen


def test_every_switch_survives_being_ticked(panel, sent):
    """A tripwire, and it is here because the fourth switch did not.

    _on_overlay_toggled used to index an anonymous three-key dict of status
    lines with [key], so adding the surface-analysis switch wired the
    layers, the checkbox and the want list correctly and still put
    `KeyError: 'sfc'` on screen the first time Evan ticked it -- every
    other test in this file drove the layers or the wants and none of them
    drove the GESTURE for a key other than nws.

    So: every key the panel knows about goes through the real handler, and
    the two per-key tables have to agree on their keys.
    """
    import fb_mapwin
    assert set(fb_mapwin.MesoPanel.OVERLAY_STATUS) == \
        set(fb_mapwin.MesoPanel.OVERLAY_LAYERS)
    for key, layers in fb_mapwin.MesoPanel.OVERLAY_LAYERS.items():
        for on in (True, False):
            del sent[:]
            panel._on_overlay_toggled(key, on)
            for layer in layers:
                want = "'%s', %s" % (layer, "true" if on else "false")
                assert [j for j in sent if want in j], (key, layer, on)
    assert panel.status.text()


def test_a_switch_drives_the_viewers_layers_not_a_rebuild(panel, sent):
    """The page already holds the bundle when a switch flips, so this is a
    repaint. Anything that re-ran the engine here would make an overlay cost
    what a product costs."""
    panel._on_overlay_toggled("nws", True)
    assert [j for j in sent if "'wwa', true" in j]
    assert [j for j in sent if "'spcww', true" in j]
    assert [j for j in sent if "'disc', true" in j]
    assert [j for j in sent if "'otlk', true" in j]
    assert not [j for j in sent if "FB_LOAD" in j]
    # ...and HARD: this is a real gesture, the one push that overrules a
    # rack choice rather than yielding to it.
    assert not [j for j in sent if "'otlk', true, true" in j]


def test_the_re_arm_is_soft_and_the_parked_off_is_hard(panel, sent):
    """_push_globe_overlay_layers fires on every bundle refresh and payload
    swap; pushed hard it re-ticked the outlook the reader had just unticked
    on the rack. Soft while live, so the rack's word stands -- and still
    hard OFF while the rail is parked, because a live overlay over a
    browsed hour is a lie whoever asked for it."""
    panel.globe_nws.setChecked(True)
    try:
        del sent[:]
        panel._push_globe_overlay_layers()
        assert [j for j in sent if "'otlk', true, true)" in j], \
            "the re-arm pushed hard and would stomp a rack choice"
        assert not [j for j in sent if "'otlk', true);" in j]
        del sent[:]
        panel._globe_when = object()          # a parked rail
        panel._push_globe_overlay_layers()
        assert [j for j in sent if "'otlk', false);" in j], \
            "the parked force-off went missing"
        assert not [j for j in sent if ", true)" in j], \
            "a parked push must be hard: the rack cannot keep a live " \
            "overlay over a browsed hour"
    finally:
        panel._globe_when = None
        panel.globe_nws.setChecked(False)


def test_the_bundle_is_pushed_once_per_page(panel, sent, monkeypatch):
    """It is megabytes and a product click is a payload swap. Pushing it
    again on every swap would spend a browser round trip on data the page
    already has."""
    monkeypatch.setattr(panel._owner, "globe_overlay_json",
                        lambda: '{"built":"x"}', raising=False)
    panel._globe_overlay_stamp = None
    assert panel._push_globe_overlay()
    assert len([j for j in sent if "FB_OVERLAY" in j]) == 1
    assert panel._push_globe_overlay()
    assert len([j for j in sent if "FB_OVERLAY" in j]) == 1
    assert panel._push_globe_overlay(force=True)
    assert len([j for j in sent if "FB_OVERLAY" in j]) == 2


def test_a_fresh_page_load_forgets_what_the_old_one_held(panel):
    """A loaded page is a fresh document holding nothing. Remembering the old
    page's bundle is how the satellite came back only when the next fetch
    landed."""
    panel._globe_overlay_stamp = 12345
    panel._globe_web = None
    panel._globe_load_done(False)
    assert panel._globe_overlay_stamp is None


def test_a_saved_globe_carries_what_was_on_it(panel, tmp_path):
    """The preview holds no overlays by design -- they are pushed into the
    running page so a 45-minute rebuild does not decide how old the
    satellite is. That is right for the file the app keeps reloading and
    wrong for the file you asked it to keep, so the COPY gets the bundle
    spliced in, with the layers that were showing beside it."""
    import fb_meso_web
    lon = np.arange(-100, -80, 2.0)
    lat = np.arange(30, 40, 2.0)
    gx, gy = np.meshgrid(lon, lat)
    u = np.full(gx.shape, 20.0)
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="X",
                         source="fixture", step_deg=2.0)
    kept = fb_meso_web.emit(str(tmp_path), "kept", [t],
                            meta={"title": "T", "source": "s", "valid": "v"})
    blob = json.dumps({"built": "2026-09-05T20:44:00Z",
                       "nws": {"valid": "20:42 UTC", "alerts": [],
                               "watches": [], "mcds": [], "mpds": []}})
    panel._write_baked(kept, blob,
                       json.dumps({"sat": True, "wwa": True, "fill": False,
                                   "otlk": True, "otlkday": 2, "fillA": 0.55,
                                   "env": "sst"}))
    html = open(kept, encoding="utf-8").read()
    i = html.index(panel._DATA_TAG) + len(panel._DATA_TAG)
    data = json.loads(html[i:html.index("</script>", i)].replace("<\\/", "</"))
    assert data["overlays"]["nws"]["valid"] == "20:42 UTC"
    assert data["overlays"]["on"] == ["otlk", "sat", "wwa"], \
        "the outlook day leaked into the flag list, or a flag was lost"
    assert data["overlays"]["otlkday"] == 2, \
        "a globe saved showing tomorrow's outlook would open on today's"
    assert data["overlays"]["fillA"] == 0.55, \
        "a globe saved with the fill thinned would open at full weight"
    assert data["tiles"] and data["meta"]["title"] == "T"


def test_a_globe_with_no_overlay_up_is_saved_untouched(panel, tmp_path,
                                                       monkeypatch):
    """Nothing switched on is nothing to bake. The saved file has to come
    out byte for byte the copy _keep_preview made."""
    import fb_meso_web
    gx, gy = np.meshgrid(np.arange(-100, -80, 2.0), np.arange(30, 40, 2.0))
    u = np.full(gx.shape, 20.0)
    t = fb_meso_web.tile(gx, gy, u, np.zeros_like(u), name="X",
                         source="fixture", step_deg=2.0)
    kept = fb_meso_web.emit(str(tmp_path), "kept2", [t],
                            meta={"title": "T", "source": "s", "valid": "v"})
    before = open(kept, encoding="utf-8").read()
    monkeypatch.setattr(panel._owner, "globe_overlay_json",
                        lambda: '{"built":"x"}', raising=False)
    panel._bake_overlay_into(kept)          # every switch is off
    assert open(kept, encoding="utf-8").read() == before


def test_the_fine_sheets_are_rebuilt_when_the_view_moves(panel):
    """The mosaics and the cloud sheet ship over the box that was in view.
    A crisp sheet over Kansas is no answer to a map now showing Ohio, so a
    pan or a zoom is reason to refetch however young the bundle is."""
    own = panel._owner
    own._globe_overlay_focus = [-100.0, -80.0, 30.0, 45.0]
    assert not own._focus_drifted([-100.0, -80.0, 30.0, 45.0])
    assert not own._focus_drifted([-102.0, -82.0, 30.0, 45.0])   # small pan
    assert own._focus_drifted([-85.0, -65.0, 30.0, 45.0])        # panned off
    assert own._focus_drifted([-100.0, -80.0, 15.0, 60.0])        # zoomed out
    assert own._focus_drifted([-95.0, -93.0, 37.0, 39.0])        # zoomed in
    assert own._focus_drifted([-160.0, -20.0, 5.0, 70.0])        # zoomed out
    # nothing to compare against: the first tick after a switch always goes
    own._globe_overlay_focus = None
    assert own._focus_drifted([-100.0, -80.0, 30.0, 45.0])
    # a page that cannot say where it is looking has no focus to chase
    assert not own._focus_drifted(None)


def test_the_meso_loop_sharpens_only_a_whole_picture(panel, started,
                                                     tmp_path, monkeypatch):
    """THE TWIN'S RULE, on the twin. Evan: "you need to base the loading on
    the zoom last, always sharpen after the entire image is loaded."

    So a page holding nothing -- or holding a bundle that predates the
    switch just flipped on -- is fetched WHOLE, and the fine sheets for the
    box in view are the pass that runs after it. A bundle that already
    carries every layer IS the whole image, so its refresh may aim at the
    view straight away."""
    own = panel._owner
    box = [-100.0, -80.0, 30.0, 45.0]
    path = str(tmp_path / "overlay.json")
    keep = (getattr(own, "_globe_overlay_blob", ""),
            getattr(own, "_globe_overlay_want", ()))
    try:
        own._globe_overlay_proc = None
        own._globe_overlay_blob = ""
        own._globe_overlay_want = ()
        own._start_overlay_fetch(("sat", "radar"), path, 1e12, box, True)
        own._globe_overlay_proc = None
        assert started, "no fetch was started"
        assert "--focus" not in started[-1][1], \
            "the first pass was aimed at the view instead of the world"

        # the radar switch comes on over a satellite-only bundle: still a
        # picture with a hole in it, so still the whole pass
        own._globe_overlay_blob = '{"sat":{}}'
        own._globe_overlay_want = ("sat",)
        own._start_overlay_fetch(("sat", "radar"), path, 1e12, box, True)
        own._globe_overlay_proc = None
        assert "--focus" not in started[-1][1], \
            "a bundle missing a layer was sharpened before it was complete"

        # ...and now it is whole, so the refresh sharpens it
        own._globe_overlay_want = ("sat", "radar")
        own._start_overlay_fetch(("sat", "radar"), path, 1e12, box, True)
        own._globe_overlay_proc = None
        assert "--focus" in started[-1][1], \
            "a complete picture was never sharpened"
    finally:
        own._globe_overlay_proc = None
        own._globe_overlay_blob, own._globe_overlay_want = keep


def test_the_view_box_is_asked_of_the_page(panel, sent, monkeypatch):
    """The camera lives in the viewer -- a flat sector has a rectangle
    outright, a sphere has to be asked what its face covers -- so the box is
    read from the page rather than tracked in the panel."""
    seen = []
    panel.globe_view_box(seen.append)
    assert [j for j in sent if "FB_VIEW" in j]
    assert seen == [None], "a page that said nothing should answer None"


def test_nothing_is_fetched_while_every_switch_is_off(panel, started,
                                                     monkeypatch):
    """A globe nobody is overlaying must not touch the network."""
    own = panel._owner
    monkeypatch.setattr(own, "_meso", panel, raising=False)
    monkeypatch.setattr(own, "_globe_overlay_path",
                        lambda: "/nonexistent/overlay.json")
    own._globe_overlay_proc = None
    own._globe_overlay_tick()
    assert started == []


def test_a_switch_on_and_no_bundle_sends_the_fetcher(panel, started,
                                                     monkeypatch, tmp_path):
    """The other half of the rule. What is asked for reaches the subprocess
    as its --want list, so a reader who turned on radar alone does not pay
    for a five-bird satellite mosaic."""
    own = panel._owner
    monkeypatch.setattr(own, "_meso", panel, raising=False)
    monkeypatch.setattr(own, "_globe_overlay_path",
                        lambda: str(tmp_path / "overlay.json"))
    own._globe_overlay_proc = None
    panel.globe_radar.setChecked(True)
    try:
        own._globe_overlay_tick()
    finally:
        panel.globe_radar.setChecked(False)
    assert len(started) == 1, started
    argv = started[0][1]
    assert argv[0].endswith("fb_globe_overlays.py")
    assert "--want" in argv and argv[argv.index("--want") + 1] == "radar"


def test_only_one_fetch_is_in_flight_at_a_time(panel, started, monkeypatch):
    """It is a satellite warp and an MRMS decode. Two at once is twice the
    memory for one answer, and the second would land on the first's file."""
    own = panel._owner
    monkeypatch.setattr(own, "_meso", panel, raising=False)
    own._globe_overlay_proc = object()          # one already running
    panel.globe_radar.setChecked(True)
    try:
        own._globe_overlay_tick()
    finally:
        panel.globe_radar.setChecked(False)
        own._globe_overlay_proc = None
    assert started == []


def test_a_fine_sheet_is_sized_to_the_box_not_to_a_constant():
    """A focus sheet is worth exactly as many pixels as the pane can show,
    plus room to zoom before the next refetch -- a property of the PANE, not
    of the ground. Fixed at 24 px/deg it upsampled a tight sector and, over a
    wide one, was refused outright; either way the reader got the 6 px/deg
    world sheet under a view at seventeen."""
    tight = GO._focus_ppd([-100.0, -80.0, 30.0, 45.0])
    wide = GO._focus_ppd([-200.0, -100.0, -5.0, 35.0])
    assert tight == GO.SAT_NATIVE_PPD          # capped: nothing finer exists
    assert GO.SAT_PPD * 4 < wide < GO.SAT_NATIVE_PPD
    # However wide the box, the sheet stays about the same number of pixels.
    for span in (20.0, 60.0, 100.0, 150.0):
        box = [0.0, span, 0.0, span / 2.0]
        px = span * GO._focus_ppd(box)
        assert px <= GO.SAT_FOCUS_PX + 1, (span, px)

    # And never coarser than the world sheet it is meant to improve on.
    assert GO._focus_ppd([0.0, 350.0, 0.0, 20.0]) >= GO.SAT_PPD
    # The cap belongs to the feed: radar's ceiling is RainViewer's, not the
    # satellite pyramid's.
    assert GO._focus_ppd([-12.0, 30.0, 36.0, 60.0],
                         native=GO.RADAR_NATIVE_PPD) > GO.SAT_NATIVE_PPD


def test_a_view_across_the_dateline_still_gets_a_fine_sheet():
    """The flat view pans without wrapping, so a Pacific sector reports as
    -200..-100 -- the same ground as 160..260. Folded into [-180, 180] it
    came back as its own complement, 260 degrees wide, and was refused for
    being too big: the view most in need of a fine sheet was the one that
    could never be given one."""
    world = list(GO.WORLD_EXTENT)
    box = GO._clip_focus([-200.0, -100.0, -5.0, 35.0], world)
    assert box == [-200.0, -100.0, -5.0, 35.0]
    # The same ground described the other way round is equally acceptable.
    same = GO._clip_focus([160.0, 260.0, -5.0, 35.0], world)
    assert same == [160.0, 260.0, -5.0, 35.0]
    # Latitude is still clipped to the layer, and a genuinely global box is
    # still refused.
    high = GO._clip_focus([-200.0, -100.0, -5.0, 95.0], world)
    assert high[3] == 85.0
    assert GO._clip_focus([-180.0, 180.0, -40.0, 40.0], world) is None
    # A REGIONAL extent is a real edge, and the box is brought into its frame
    # before being clipped to it.
    reg = [100.0, 200.0, -20.0, 20.0]
    shifted = GO._clip_focus([-200.0, -170.0, -5.0, 5.0], reg)
    assert shifted == [160.0, 190.0, -5.0, 5.0]


def test_a_disk_is_put_in_the_boxs_frame_before_it_is_clipped(monkeypatch):
    """Same fault one layer down. geo_disk_extent files Himawari's disk at
    69..212 and GOES-18's at -208..-66; a Pacific box at -200..-100 overlaps
    both on the ground and neither as numbers, so the mosaic came back
    missing the bird that covers half of it."""
    seen = []

    def fake_counts(SM, sat_id, win, wpx, hpx, product, max_tiles):
        seen.append(sat_id)
        return None                      # nothing drawn; we want the ASK

    monkeypatch.setattr(GO, "_fetch_ir", fake_counts)
    monkeypatch.setattr(GO, "_fetch_met_ir",
                        lambda *a, **k: None)
    GO._cloud_mosaic([-200.0, -100.0, -5.0, 35.0], 4.0, max_tiles=4)
    assert "himawari" in seen, "the bird west of the dateline was not asked"
    assert "goes-18" in seen


def test_the_worldwide_composite_is_never_finer_than_what_came_back():
    """RainViewer's zoom is picked by tile budget, so the source resolution
    is a property of the box. A world ask lands on zoom 3 -- 5.7 px/deg --
    and building an 8 px/deg sheet of it is a third more bytes carrying
    nothing new."""
    import radar_world as RW
    z = RW._pick_zoom(GO.WORLD_EXTENT, None, 1)
    src = 256.0 * 2 ** z / 360.0
    assert src < GO.RADAR_PPD, "this test is only meaningful while it is"
    # A sector reaches further into the pyramid, which is the whole reason
    # the focus sheet is worth fetching at all.
    assert RW._pick_zoom([-12.0, 30.0, 36.0, 60.0], None, 1) > z


def test_a_disc_view_is_refused_a_fine_sheet():
    """The limit's remaining job. A sphere or a polar cap answers FB_VIEW
    with the ground inside a fixed radius of whatever faces the reader -- the
    same span at every zoom -- and draws it at about 3 px/deg. A fine sheet
    there is pixels the projection cannot put on screen, fetched from three
    birds, every refresh. Read out of the viewer so that changing the disc's
    radius fails HERE rather than quietly turning the fetch back on."""
    import re
    with open(os.path.join(HERE, "gui_web", "meso_globe.html"),
              encoding="utf-8") as fh:
        src = fh.read()
    # The cap, wherever FB_VIEW keeps it. It used to be a bare `var r = 70`
    # that was also the whole answer; the box is measured off the
    # projection now (see meso_globe's FB_VIEW), and this cap is what still
    # bounds a globe pulled all the way out — which is the only case this
    # test is about.
    m = re.search(r"window\.FB_VIEW\s*=.*?var rx\s*=\s*(\d+)", src, re.S)
    assert m, "FB_VIEW no longer reports a disc radius"
    disc_span = 2 * int(m.group(1))
    assert disc_span > GO.FOCUS_MAX_SPAN_DEG, (
        "a disc view (%d deg across) would now be given a fine sheet"
        % disc_span)
    world = list(GO.WORLD_EXTENT)
    half = disc_span / 2.0
    assert GO._clip_focus([-half, half, -half, half], world) is None
    # ...while a flat sector wider than a hemisphere still gets one.
    assert GO._clip_focus([-200.0, -100.0, -5.0, 35.0], world) is not None


def test_the_warm_half_of_the_band_arrives_as_cloud():
    """No absolute threshold can have it. Trade cumulus tops at +14 C and the
    clear North Atlantic sea surface reads +15 C in the same hour -- move the
    clear end warm enough to draw the one and you have painted the other.
    What separates them is the sky around them."""
    ppd = 10.0
    ok = np.ones((200, 200), bool)
    sea = np.full((200, 200), 25.0)          # a warm tropical scene
    cumulus = sea.copy()
    cumulus[95:105, 95:105] = 12.0           # a 1-degree cloud, 13 K colder

    assert GO._cloud_rgba(cumulus, ok)[100, 100, 3] == 0, \
        "the absolute test is not supposed to be able to see this"
    lit = GO._cloud_rgba(cumulus, ok, ppd=ppd)
    assert lit[100, 100, 3] > 120, "warm low cloud still missing"
    assert lit[5, 5, 3] == 0, "and the clear sea beside it was painted"
    # Drawn in the grey it deserves: visible, but nothing like a cold top.
    assert 140 < int(lit[100, 100, 0]) < 200


def test_a_uniform_scene_is_never_cloud_however_warm_or_cold():
    """The property that makes a relative test safe at any latitude. A flat
    field has no depression in it, so the clear-sky term says nothing and
    only the thermometer speaks -- which is why a mid-latitude ocean at +15
    stays empty while tropical cloud at +12 does not."""
    ok = np.ones((120, 120), bool)
    for t in (28.0, 15.0, 2.0):
        flat = np.full((120, 120), t)
        assert GO._cloud_rgba(flat, ok, ppd=10.0)[..., 3].max() == 0, t
    # Cold enough and the thermometer alone still answers, flat or not.
    frigid = np.full((120, 120), GO.CLOUD_SOLID_C - 5.0)
    assert GO._cloud_rgba(frigid, ok, ppd=10.0)[..., 3].min() == 255


def test_a_mountain_range_is_not_a_cloud():
    """Why the reference is a CLOSING and not a windowed maximum. Both fill in
    cold patches; only the closing leaves cold structure larger than its
    element where it found it. Measured with a maximum filter: Queensland
    drew as cloud at local noon with a false rim on the Gulf of Carpentaria,
    and the Andes drew as a permanent white ridge."""
    ppd = 10.0                                # 0.1 deg a pixel
    ok = np.ones((200, 200), bool)
    scene = np.full((200, 200), 25.0)
    scene[:, 60:120] = 5.0                    # a 6-degree ridge, 20 K colder
    scene[20:30, 150:160] = 5.0               # a 1-degree cloud, same depth
    out = GO._cloud_rgba(scene, ok, ppd=ppd)
    assert out[100, 90, 3] < 40, "the ridge drew as cloud"
    assert out[25, 155, 3] > 150, "the cloud beside it did not draw"


def test_without_a_scale_the_layer_falls_back_to_the_thermometer():
    """`ppd` is what the clear-sky test costs, and a caller that cannot say
    what its pixels are worth (or a box with no scipy behind it) gets the
    absolute test on its own rather than a wrong reference."""
    ok = np.ones((60, 60), bool)
    scene = np.full((60, 60), 25.0)
    scene[20:30, 20:30] = 10.0
    assert GO._cloud_rgba(scene, ok)[25, 25, 3] == 0
    assert GO._cloud_rgba(scene, ok, ppd=10.0)[25, 25, 3] > 0
    # The cold half is unchanged either way -- this only ever adds.
    cold = np.full((60, 60), -50.0)
    assert (GO._cloud_rgba(cold, ok)[..., 3]
            == GO._cloud_rgba(cold, ok, ppd=10.0)[..., 3]).all()


def test_the_cone_charts_get_zone_geometry_too():
    """fetch_tc_zone_geoms feeds tropical_atl/epac's fetch_and_plot_wwa: the
    same courtesy-sketch trap, cured with the same zone resolve -- kept in
    shapely so the fill hugs the coast and keeps its holes. Marine-only
    alerts stay off (the water is NHC's breakpoint layer's job), and a dead
    zone endpoint falls back to the sketch instead of a blank chart."""
    import wwa_overlay as W
    dense = [[-160.2 + 0.0035 * i, 21.8 + (0.004 if i % 2 else 0.0)]
             for i in range(40)]
    dense += [[-160.06, 22.05], [-160.2, 22.05], dense[0]]
    marine = {"geometry": None,
              "properties": {"event": "Tropical Storm Watch",
                             "affectedZones":
                                 ["https://api.weather.gov/zones/forecast/PHZ110"]}}
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat(), marine]), \
         mock.patch.object(W, "_resolve_zone_geoms",
                           return_value={"HIZ001": [dense]}):
        out = W.fetch_tc_zone_geoms()
    assert len(out) == 1, "the marine-only watch should stay off the chart"
    ev, geom, is_marine = out[0]
    assert ev == "Tropical Storm Watch" and is_marine is False
    assert len(geom.exterior.coords) > 30, "the sketch shipped, not the zones"
    # land_only=False adds the marine side as its OWN entry, flagged, so the
    # PNG can keep skipping it while the interactive viewer draws it.
    sea = [[-160.5, 21.5], [-159.0, 21.5], [-159.0, 22.5],
           [-160.5, 22.5], [-160.5, 21.5]]
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat(), marine]), \
         mock.patch.object(W, "_resolve_zone_geoms",
                           return_value={"HIZ001": [dense], "PHZ110": [sea]}):
        out = W.fetch_tc_zone_geoms(land_only=False)
    assert [(e, m) for e, _, m in out] == [("Tropical Storm Watch", False),
                                           ("Tropical Storm Watch", True)]
    with mock.patch.object(W, "_fetch_active_features",
                           return_value=[_ts_watch_feat()]), \
         mock.patch.object(W, "_resolve_zone_geoms", return_value={}):
        out = W.fetch_tc_zone_geoms()
    assert len(out) == 1 and len(out[0][1].exterior.coords) == 5
