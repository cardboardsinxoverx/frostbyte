"""The Meteosat night fill, and the one rule it was missing: never serve
IR-only for daylit ground.

THE RULES THIS FILE PINS.

1. A TORN SLOT IS NOT NIGHTFALL. When the IODC natural-colour GetMap comes
   back a non-image -- GeoServer answers its errors in XML, so the day half
   of the composite is simply absent -- _eumetview_frame used to hand the
   10.8 um window straight back as the frame. Over the night side that is
   the whole point of the function; over daylit ground it invents a night
   sky, and the walk cannot tell, because coverage is judged on the
   composite the fill has already made complete. It is refused now, and
   _eumetview_walk steps back a slot instead.

2. NIGHT IS STILL NIGHT. The gate is not allowed to cost the fill its day
   job: after dark, with the visible layer empty OR absent, the IR still
   arrives labelled as the IR.

3. A HOLE IN DAYLIGHT IS COUNTED AGAINST THE DAYLIGHT ONLY. An ingest still
   in progress renders granule-shaped gaps; filled with IR those read on the
   map as rectangles of night at noon. Measured against the lit part of the
   box, so a frame that is merely half night is untouched, and a small hole
   still gets its fill rather than costing the whole slot.

4. THE TERMINATOR IS NOT A TEAR. The frame this function exists for -- dark
   exactly where the sun is genuinely down -- has to survive all of the
   above, or the IODC map goes back to being black behind the terminator.

Nothing here touches the network or the cache: every test stands in for
_eumetview_getmap itself, which is the only door either of those goes
through. And the sun is read from where it actually is at the moment the
test runs (_lit_box / _night_box / _terminator_box, off the same
sat._solar_zenith_cos the gate uses), so these pin behaviour rather than a
time of day -- none of them is green only between breakfast and lunch.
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
import datetime as dt

import numpy as np

import sector_map

# The only bird with a day/night pair: MTG's GeoColour composites its own
# night side, so meteosat-9 is the whole subject here.
CFG = sector_map._EUMETVIEW_LAYERS["meteosat-9"]
DAY, NIGHT, DAY_LBL, NIGHT_LBL, STEP = CFG

DAYPIX = 200        # a lit natural-colour raster
IRPIX = 77          # the 10.8 um window, told apart by its value alone


def _now_floor():
    """The newest slot on the bird's own cadence, the way the walk floors it."""
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, second=0,
                                                   microsecond=0)
    return now.replace(minute=(now.minute // STEP) * STEP)


def _raster(h, w, value, alpha=255):
    a = np.zeros((h, w, 4), np.uint8)
    a[..., :3] = value
    a[..., 3] = alpha
    return a


def _subsolar(when):
    """(lon, lat) of the point the sun is straight over at `when`, to the
    degree. Found by search rather than by inverting the almanac, so the test
    and the gate cannot drift apart over which formula they mean."""
    import sat
    lat = np.arange(-89.5, 90.0, 1.0)
    lon = np.arange(-179.5, 180.0, 1.0)
    cz = sat._solar_zenith_cos(lat[:, None], lon[None, :], when)
    i, j = np.unravel_index(int(np.argmax(cz)), cz.shape)
    return float(lon[j]), float(lat[i])


def _box(lon_c, lat_c, half=15.0):
    """A square box around a point, in this module's [W, E, S, N] order.

    Longitudes are left unwrapped on purpose -- the solar geometry is periodic
    and the WMS never sees these, so a box that runs past the date line is
    still an honest box."""
    return [lon_c - half, lon_c + half, lat_c - half, lat_c + half]


def _lit_box(when):
    """Ground with the sun overhead: the case the gate exists for."""
    lon, lat = _subsolar(when)
    return _box(lon, lat)


def _night_box(when):
    """The antipode of that: the case the night fill exists for."""
    lon, lat = _subsolar(when)
    return _box(lon + 180.0, -lat)


def _terminator_box(when, half=15.0):
    """A box the evening terminator runs down the middle of.

    Swept rather than computed: where the line falls in longitude depends on
    the season and on the latitudes in the box, and a test that guessed would
    quietly become a daylight test in December."""
    lon, lat = _subsolar(when)
    best = None
    for off in np.arange(55.0, 125.0, 1.0):
        box = _box(lon + float(off), lat, half)
        frac = float(sector_map._eumetview_daylight(box, when).mean())
        if best is None or abs(frac - 0.5) < abs(best[1] - 0.5):
            best = (box, frac)
    return best[0]


def _sliver_box(when, half=15.0):
    """A box the terminator has all but swept: a wedge of daylight left in a
    night sky, which is the case the gate deliberately stands down for."""
    lon, lat = _subsolar(when)
    best = None
    for off in np.arange(60.0, 130.0, 0.5):
        box = _box(lon + float(off), lat, half)
        frac = float(sector_map._eumetview_daylight(box, when).mean())
        if frac <= 0.0:
            continue
        if best is None or abs(frac - 0.05) < abs(best[1] - 0.05):
            best = (box, frac)
    return best[0]


def _lit_pixels(extent, when, h, w):
    """The true lit mask at the raster's OWN lattice, north row first.

    Deliberately finer than the 24x24 grid the gate samples: a frame painted
    against this and accepted by that is the two agreeing about where the
    terminator is."""
    import sat
    lon0, lon1, lat0, lat1 = extent
    lon = lon0 + (lon1 - lon0) * (np.arange(w) + 0.5) / w
    lat = lat1 - (lat1 - lat0) * (np.arange(h) + 0.5) / h
    return (sat._solar_zenith_cos(lat[:, None], lon[None, :], when)
            > sector_map._EUMETVIEW_LIT_COS)


def test_the_daylight_grid_is_north_first():
    """Row 0 is the north edge, because the raster it is laid over starts
    there. Flip it and the gate judges a terminator frame against a mirrored
    sun -- invisible for an east/west terminator, wrong for a solstice one."""
    when = dt.datetime(2026, 6, 21, 12, 0)          # northern solstice, noon
    lit = sector_map._eumetview_daylight([-10, 10, -80, 80], when)
    assert lit.shape == (sector_map._EUMETVIEW_LIT_GRID,) * 2
    assert lit[0].all(), "the top row is 77N at midsummer -- polar day"
    assert not lit[-1].any(), "the bottom row is 77S -- polar night"


def test_a_torn_daylit_slot_is_refused_and_the_walk_steps_back(monkeypatch):
    """The bug Evan photographed: dark, sharp-edged rectangles over Arabia at
    two in the afternoon. The RGB answered a non-image for three slots running,
    this handed back the IR outright, and the tiles built from it were served
    as the newest thing at their place for six hours. Here it is the newest
    slot that is torn: it gets refused, and the walk takes the slot before it
    rather than inventing a night."""
    when = _now_floor()
    box = _lit_box(when)
    seen = []
    newest = {}

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        seen.append((layer, at))
        newest.setdefault("t", at)              # the walk asks newest-first
        if layer == DAY:
            return None if at == newest["t"] else _raster(h, w, DAYPIX)
        return _raster(h, w, IRPIX)

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    monkeypatch.setattr(sector_map, "_eumetview_cov", {})

    got = sector_map._eumetview_walk(CFG, box, 60, 40, "meteosat-9")
    assert got is not None, "the walk gave up rather than stepping back"
    arr, at, label = got
    assert at == newest["t"] - dt.timedelta(minutes=STEP), "not one slot back"
    assert label == DAY_LBL, f"the night label reached daylit ground: {label}"
    assert int(arr[..., :3].mean()) == DAYPIX, "the frame served is not the lit one"

    # The refusal happens before the fill is even asked for: there is nothing
    # to composite, so the second GetMap is a request nobody needs.
    assert (NIGHT, newest["t"]) not in seen, "the IR was fetched for a torn slot"
    # And the slot itself, asked for directly, is simply not a frame.
    assert sector_map._eumetview_frame(CFG, box, 60, 40, newest["t"]) is None


def test_a_night_slot_still_fills_the_ir(monkeypatch):
    """No regression on the path the fill was written for. Without it the IODC
    map goes transparent along the terminator and black behind it, which on a
    picker reads as broken rather than as nighttime."""
    when = _now_floor()
    box = _night_box(when)
    assert float(sector_map._eumetview_daylight(box, when).mean()) == 0.0

    # The visible layer answers, with nothing in it -- what an RGB looks like
    # after dark.
    def _empty_day(layer, extent, w, h, at, timeout=60, cache_only=False):
        if layer == DAY:
            return _raster(h, w, 0, alpha=0)
        return _raster(h, w, IRPIX)

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _empty_day)
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None, "night lost its fill"
    arr, label = got
    assert label == NIGHT_LBL
    assert (arr[..., 0] == IRPIX).all(), "the IR did not reach the dark"
    assert (arr[..., 3] == 255).all(), "the frame is still holed"

    # And the branch the gate actually guards: no visible layer at all. Over
    # the night side that is still an honest frame.
    def _no_day(layer, extent, w, h, at, timeout=60, cache_only=False):
        return None if layer == DAY else _raster(h, w, IRPIX)

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _no_day)
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None, "the gate refused a frame over the night side"
    arr, label = got
    assert label == NIGHT_LBL
    assert (arr[..., 0] == IRPIX).all()


def test_a_holed_daylit_slot_is_refused_but_a_small_hole_still_fills(monkeypatch):
    """An ingest still in progress renders granule-shaped transparent gaps.
    Filled with IR over daylight those are the rectangles; the frame loses to
    the previous slot. A gap small enough to be weather-shaped rather than
    ingest-shaped is filled as before -- the gate is a refusal of invented
    nights, not of the fill itself."""
    when = _now_floor()
    box = _lit_box(when)
    assert float(sector_map._eumetview_daylight(box, when).mean()) > 0.9
    hole = {"cols": 24}                          # of 60 -> 40% of a lit box

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        if layer != DAY:
            return _raster(h, w, IRPIX)
        a = _raster(h, w, DAYPIX)
        a[:, :hole["cols"], 3] = 0
        return a

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    assert sector_map._eumetview_frame(CFG, box, 60, 40, when) is None

    hole["cols"] = 6                             # 10%, under the quarter
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None, "a small hole cost the whole slot"
    arr, label = got
    assert label == f"{DAY_LBL} + {NIGHT_LBL}"
    assert (arr[:, :6, 0] == IRPIX).all(), "the hole went unfilled"
    assert (arr[:, 6:, 0] == DAYPIX).all(), "the fill spilled past the hole"


def test_empty_space_around_the_disk_is_not_a_tear(monkeypatch):
    """A Meteosat window is a DISK'S BOUNDING BOX, and a disk fills pi/4 of
    that -- so a frame with nothing whatever wrong with it arrives a fifth to a
    third transparent (measured across this cache's own IODC windows: 0.19 to
    0.25, and further where EUMETView clips inside the true limb). Around
    09:00Z the whole IODC box is daylit, so a gate that counted every dark
    pixel against the daylight would refuse the bird outright for hours.

    Empty space takes no fill -- the IR is the same disk, and the composite
    stays transparent out there -- so it can read as nothing at all, least of
    all as an invented night. Only what the fill actually paints is counted."""
    when = _now_floor()
    box = _lit_box(when)
    h, w = 40, 60
    yy = (np.arange(h)[:, None] - (h - 1) / 2.0) / ((h - 1) / 2.0)
    xx = (np.arange(w)[None, :] - (w - 1) / 2.0) / ((w - 1) / 2.0)
    disk = (yy ** 2 + xx ** 2) <= 0.92 ** 2          # clipped inside the limb

    def _getmap(layer, extent, ww, hh, at, timeout=60, cache_only=False):
        a = _raster(hh, ww, IRPIX if layer == NIGHT else DAYPIX)
        a[~disk, 3] = 0                              # the same footprint twice
        return a

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    assert float((~disk).mean()) > 0.25, "the box is not empty enough to prove it"
    got = sector_map._eumetview_frame(CFG, box, w, h, when)
    assert got is not None, "empty space around the disk cost the whole frame"
    arr, _label = got
    assert (arr[disk, 0] == DAYPIX).all(), "the disk lost its picture"
    assert (arr[~disk, 3] == 0).all(), "the fill painted space"


def test_a_wedge_of_daylight_in_a_night_box_does_not_cost_the_frame(monkeypatch):
    """A box the terminator has nearly finished sweeping is the night side with
    a sliver left, and both tests stand down under a tenth of daylight.

    Two reasons, and the second is why the FILL test carries the floor too. The
    fraction is measured over the lit area, so under a sliver it is divided by
    almost nothing -- one dark bay decides the frame. And the sliver is exactly
    where the visible layer is weakest: the sun is ten degrees up, ocean under
    it returns almost nothing, and 'almost nothing' is what this function
    already calls dark. Refuse there and the walk goes back two hours to escape
    a wedge of terminator, which is the artefact it was written to avoid."""
    when = _now_floor()
    box = _sliver_box(when)
    frac = float(sector_map._eumetview_daylight(box, when).mean())
    assert 0.0 < frac <= 0.10, f"not a sliver: {frac}"

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        if layer != DAY:
            return _raster(h, w, IRPIX)
        return _raster(h, w, 0, alpha=0)         # the worst case: nothing at all

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    # Without the floor the fill test would measure 1.0 here -- every pixel is
    # dark, so every lit pixel is -- and refuse a frame whose only fault is
    # that the sun has not quite finished setting on it.
    assert got is not None, "a wedge of terminator cost the whole frame"
    assert got[1] == NIGHT_LBL
    assert (got[0][..., 0] == IRPIX).all()


def test_a_true_terminator_frame_is_still_accepted(monkeypatch):
    """Dark where the sun is genuinely down. The whole map west of the line is
    a picture and the whole map east of it is the IR, and the gate has to know
    the difference between that and a tear."""
    when = _now_floor()
    box = _terminator_box(when)
    frac = float(sector_map._eumetview_daylight(box, when).mean())
    assert 0.25 < frac < 0.75, f"the box does not straddle the line: {frac}"

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        if layer != DAY:
            return _raster(h, w, IRPIX)
        a = _raster(h, w, DAYPIX)
        a[~_lit_pixels(extent, at, h, w), 3] = 0
        return a

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None, "a real terminator was taken for a torn slot"
    arr, label = got
    assert label == f"{DAY_LBL} + {NIGHT_LBL}"
    assert (arr[..., 3] == 255).all(), "the night side went unfilled"
    lit = _lit_pixels(box, when, 40, 60)
    assert (arr[lit, 0] == DAYPIX).all(), "daylight took the IR"
    assert (arr[~lit, 0] == IRPIX).all(), "the dark kept the empty RGB"


def test_the_instant_pass_obeys_the_same_rule(monkeypatch):
    """cache_only=True is the coarse stage's read: it waits on no WMS and takes
    what is already on disk. A visible layer not cached yet lands in exactly
    the same `arr is None` branch, and that pass is where the globe gets its
    first paint -- so the rule has to hold there too, or the jolt shows an
    invented night and the fine stage quietly replaces it seconds later."""
    when = _now_floor()
    box = _lit_box(when)

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        if layer == DAY and cache_only:
            return None                          # the RGB is not on disk yet
        return _raster(h, w, IRPIX if layer == NIGHT else DAYPIX)

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    assert sector_map._eumetview_frame(CFG, box, 60, 40, when,
                                       cache_only=True) is None
    # The same slot fetched for real, RGB and all, is the frame it always was.
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None and got[1] == DAY_LBL


def test_the_gate_stands_down_when_the_almanac_is_missing(monkeypatch):
    """_eumetview_daylight answers None when sat.py cannot be imported, and a
    map is worth drawing on a machine whose heavyweight imports are still
    warming. Falling back to the behaviour that shipped before this gate is
    the safe direction: the old bug is rare and visible, no imagery at all is
    neither."""
    when = _now_floor()
    box = _lit_box(when)

    def _getmap(layer, extent, w, h, at, timeout=60, cache_only=False):
        return None if layer == DAY else _raster(h, w, IRPIX)

    monkeypatch.setattr(sector_map, "_eumetview_getmap", _getmap)
    monkeypatch.setattr(sector_map, "_eumetview_daylight",
                        lambda extent, when: None)
    got = sector_map._eumetview_frame(CFG, box, 60, 40, when)
    assert got is not None and got[1] == NIGHT_LBL
