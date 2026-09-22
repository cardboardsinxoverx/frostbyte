"""fb_slider.py -- storm-centered geostationary frames built from CIRA SLIDER tiles.

WHY THIS EXISTS.  The TC discussion's infrared read used sat_tcweb, which asks NRL
tcweb for a ready-made storm-centered product. Those are excellent images, but NRL
re-projects and republishes them on its own schedule: measured on WP122026 at
2026-08-05 0945Z, the newest frame of EVERY geo product was 04:50Z -- 4.9 h old,
and the discussion had been discarding all of it against a 3 h cutoff. The
satellite was not late; the republish was. SLIDER's band_13 for the same storm at
the same moment was 09:20Z, about half an hour old.

So this builds the frame instead of asking for one: pull the handful of SLIDER
tiles that cover the storm, stitch them, and crop a box around the center. Same
source the outlook maps already use (tropical_outlook_wpac.fetch_himawari_geocolor),
and the same registration constants -- see GEOMETRY below.

WHAT IT DOES NOT REPLACE.  Microwave. The 89/91 GHz composites come from polar
orbiters and NRL does the storm-centering; SLIDER is geostationary only. Anything
that needs to see through the cirrus canopy still goes through sat_tcweb.

GEOMETRY.  Fixed-grid scan angles, converted to the same "geostationary metres"
the maps register against: metres = 35786023 * scan_angle_rad, LINEAR -- not
height*tan(angle), which oversizes the disk ~0.77% and slides coastlines outward
from nadir (that bug is called out in tropical_outlook_wpac and is not repeated
here). The full disk is inscribed in the square image, spanning +/- 0.151872 rad.

TILES.  A full disk at zoom z is (2**z) x (2**z) tiles of 688 px. Only the tiles
overlapping the crop are fetched -- typically 4 to 9 -- so a storm crop at zoom 3
costs a fraction of the 64-tile full-disk stitch and can afford a higher zoom than
a whole-disk pull ever could.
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
import io
import json
import math
import logging
import datetime as _dt

import requests
from PIL import Image as PILImage

log = logging.getLogger(__name__)

BASE = "https://slider.cira.colostate.edu/data"
_HDRS = {"User-Agent": "Mozilla/5.0 Frostbyte/1.0"}

# Geostationary registration -- identical to the outlook maps'.
SAT_HEIGHT = 35786023.0            # metres above the ellipsoid
HALF_ANGLE = 0.151872              # full-disk limb half-angle (rad)
X_MAX = SAT_HEIGHT * HALF_ANGLE    # metres at the limb; disk spans [-X_MAX, X_MAX]
MAX_ZOOM = 3                       # deepest level SLIDER publishes

_R_EQ = 6378137.0
_R_POL = 6356752.31414
_H = 42164160.0                    # SAT_HEIGHT + _R_EQ
_E2 = 1.0 - (_R_POL * _R_POL) / (_R_EQ * _R_EQ)

# slug -> (sub-satellite longitude, sweep axis, label, ir product, wv product)
#
# Sweep: ABI sweeps 'x'; AHI, SEVIRI and FCI sweep 'y'. Getting this wrong
# rotates the geolocation.
#
# Bands are NOT common across the fleet, which is why the products live here and
# not in a global constant. ABI/AHI put the ~10.4 um clean window at band_13 and
# upper-level water vapour at band_08. MSG/SEVIRI (meteosat-0deg, meteosat-9)
# has no band_13 at all -- its 10.8 um window is band_09 and its 6.2 um vapour
# channel is band_05. MTG/FCI (meteosat-12) renumbers again and does carry
# band_13. All verified against latest_times.json per satellite.
# The last field is the TILE SIZE IN PIXELS, which is per-satellite and is NOT
# guessable: it is the native full-disk width divided by the tile grid, so AHI
# gives 688, ABI 678, SEVIRI 464 and FCI 696. Tile size is constant across zooms
# (the grid grows instead), and zoom 3 is the deepest SLIDER publishes. Assuming
# one value for the fleet silently mis-registers every other satellite -- the
# first cut of this module hardcoded 688 and would have shifted every GOES crop
# by ten pixels per tile, which is why crop_frame now refuses a tile whose size
# is not what the table promised rather than pasting it anyway.
SATELLITES = {
    "himawari":      (140.7,  "y", "Himawari-9",           "band_13", "band_08", 688),
    "goes-19":       (-75.2,  "x", "GOES-19 (East)",       "band_13", "band_08", 678),
    "goes-18":       (-137.0, "x", "GOES-18 (West)",       "band_13", "band_08", 678),
    # Indian Ocean / Africa. SLIDER's Meteosat ingest was stalled when this was
    # added -- every product on all three sats frozen at 2026-07-06 17:xx, ~30
    # days, while GOES and Himawari were minutes old. They are registered anyway
    # so the basins light up the moment the feed resumes; until then the age gate
    # in storm_frames rejects them and the caller falls back to tcweb, which is
    # exactly the behaviour before they existed. Geolocation was verified against
    # the frozen frames, since stale imagery still tests geometry fine.
    "meteosat-9":    (45.5,   "y", "Meteosat-9 (IODC)",    "band_09", "band_05", 464),
    "meteosat-0deg": (0.0,    "y", "Meteosat (0 deg)",     "band_09", "band_05", 464),
    "meteosat-12":   (0.0,    "y", "Meteosat-12 (MTG)",    "band_13", "band_08", 696),
}

# Kept for callers that just want "the IR product" without knowing the satellite;
# products are resolved per satellite inside storm_frames.
IR_PRODUCT = "ir"
WV_PRODUCT = "wv"
PRODUCT_LABELS = {
    "band_13": "Clean IR (10.4 um)",
    "band_09": "IR window (10.8 um)",
    "band_08": "Upper-level water vapour (6.2 um)",
    "band_05": "Upper-level water vapour (6.2 um)",
    "geocolor": "GeoColor",
}


def products_for(sat):
    """(ir_slug, wv_slug) for a satellite."""
    _lon, _sw, _lbl, ir, wv, _tp = SATELLITES[sat]
    return ir, wv


def resolve_product(sat, product):
    """Map the generic 'ir'/'wv' to this satellite's band slug; pass anything
    else through so a caller can still ask for 'geocolor' or a literal band."""
    ir, wv = products_for(sat)
    return {"ir": ir, "wv": wv}.get(product, product)

# Beyond this angle from the sub-satellite point the limb geometry smears badly
# enough that structure calls are not trustworthy.
MAX_VIEW_DEG = 62.0

# Some basins get a satellite named outright rather than the nearest one.
#
# The eastern and central Pacific sit far enough east of GOES-18 that a plain
# nearest-sub-point test hands the eastern half of EPAC to GOES-19, which sees
# it at a steep angle from 75.2W: the pixels are stretched along the line of
# sight and cloud-top structure -- the eye, the notch, which side of the shield
# is colder -- reads mushy well before MAX_VIEW_DEG would reject the frame.
# GOES-18 is the operational West bird for those basins and has the storm much
# closer to nadir, so EP and CP take it whenever it can see the storm at all.
BASIN_SATELLITE = {
    "ep": "goes-18",
    "cp": "goes-18",
}


def _sess(session=None):
    s = session or requests.Session()
    s.headers.update(_HDRS)
    return s


def _view_angle(lat, lon, sub_lon):
    """Great-circle angle from a satellite's sub-satellite point, in degrees."""
    return math.degrees(math.acos(max(-1.0, min(1.0,
        math.sin(math.radians(lat)) * math.sin(0.0)
        + math.cos(math.radians(lat)) * math.cos(0.0)
        * math.cos(math.radians(lon - sub_lon))))))


def pick_satellite(lat, lon, basin=None):
    """(slug, label, view_angle_deg) for the best-placed satellite, or None.

    Chosen by great-circle distance from the sub-satellite point, then rejected
    outright past MAX_VIEW_DEG -- a storm on the limb is better served by no
    imagery than by a smeared frame the vision model will read literally.

    A basin in BASIN_SATELLITE overrides the distance test with the bird that
    basin is actually forecast from, as long as it still holds the storm inside
    MAX_VIEW_DEG; past that the named bird cannot see the storm and the nearest
    one is picked as usual.
    """
    want = BASIN_SATELLITE.get((basin or "").lower())
    if want in SATELLITES:
        slon, _sweep, label, _ir, _wv, _tp = SATELLITES[want]
        d = _view_angle(lat, lon, slon)
        if d <= MAX_VIEW_DEG:
            return (want, label, d)
    best = None
    for slug, (slon, _sweep, label, _ir, _wv, _tp) in SATELLITES.items():
        d = _view_angle(lat, lon, slon)
        if best is None or d < best[2]:
            best = (slug, label, d)
    if best is None or best[2] > MAX_VIEW_DEG:
        return None
    return best


def lonlat_to_geos(lat, lon, sub_lon, sweep):
    """(x_m, y_m) on the fixed grid, or None when the point is over the horizon."""
    lat_r, lon_r = math.radians(lat), math.radians(lon)
    sub_r = math.radians(sub_lon)
    # geodetic -> geocentric latitude on the reference ellipsoid
    lat_c = math.atan(((_R_POL * _R_POL) / (_R_EQ * _R_EQ)) * math.tan(lat_r))
    r_c = _R_POL / math.sqrt(1.0 - _E2 * math.cos(lat_c) ** 2)
    dlon = lon_r - sub_r
    s_x = _H - r_c * math.cos(lat_c) * math.cos(dlon)
    s_y = -r_c * math.cos(lat_c) * math.sin(dlon)
    s_z = r_c * math.sin(lat_c)
    # Over the horizon test (GOES PUG): the point is behind the limb.
    if _H * (_H - s_x) < s_y * s_y + (_R_EQ ** 2 / _R_POL ** 2) * s_z * s_z:
        return None
    r_s = math.sqrt(s_x * s_x + s_y * s_y + s_z * s_z)
    if sweep == "x":                                   # ABI
        ang_x = math.asin(-s_y / r_s)
        ang_y = math.atan(s_z / s_x)
    else:                                              # AHI
        ang_x = math.atan(-s_y / s_x)
        ang_y = math.asin(s_z / r_s)
    return ang_x * SAT_HEIGHT, ang_y * SAT_HEIGHT


def latest_times(sat, product, session=None, timeout=20):
    """Newest-first SLIDER timestamps (ints, YYYYMMDDHHMMSS) for one product."""
    url = f"{BASE}/json/{sat}/full_disk/{product}/latest_times.json"
    try:
        r = _sess(session).get(url, timeout=timeout, allow_redirects=True)
        if r.status_code != 200:
            log.info("slider: %s %s latest_times HTTP %s", sat, product, r.status_code)
            return []
        j = json.loads(r.text)
    except Exception as e:                                    # noqa: BLE001
        log.info("slider: %s %s latest_times failed (%s: %s)", sat, product,
                 type(e).__name__, e)
        return []
    return sorted({int(t) for t in j.get("timestamps_int", []) if int(t) > 20150000000000},
                  reverse=True)


def ts_to_dt(ts):
    """SLIDER timestamp int -> aware UTC datetime."""
    s = str(ts)
    return _dt.datetime(int(s[0:4]), int(s[4:6]), int(s[6:8]),
                        int(s[8:10]), int(s[10:12]), int(s[12:14]),
                        tzinfo=_dt.timezone.utc)


def crop_frame(sat, product, ts, lat, lon, half_km=650.0, zoom=3,
               session=None, timeout=25):
    """One storm-centered crop as a PIL image, or None.

    Fetches ONLY the tiles overlapping the box, so the cost is a handful of PNGs
    rather than the whole disk. Returns None if the center is over the horizon or
    too few tiles are up (SLIDER publishes a timeslot tile by tile, so a partly
    written slot is normal and the caller should try an older one).
    """
    if sat not in SATELLITES:
        return None
    sub_lon, sweep, _label, _ir, _wv, tile_px = SATELLITES[sat]
    zoom = min(int(zoom), MAX_ZOOM)
    g = lonlat_to_geos(lat, lon, sub_lon, sweep)
    if g is None:
        return None
    gx, gy = g

    n = 2 ** zoom
    W = n * tile_px
    m_per_px = (2.0 * X_MAX) / W
    cx = (gx + X_MAX) / m_per_px                 # pixel coords, origin top-left
    cy = (X_MAX - gy) / m_per_px
    half_px = (half_km * 1000.0) / m_per_px

    x0, x1 = int(math.floor(cx - half_px)), int(math.ceil(cx + half_px))
    y0, y1 = int(math.floor(cy - half_px)), int(math.ceil(cy + half_px))
    x0, y0 = max(0, x0), max(0, y0)
    x1, y1 = min(W, x1), min(W, y1)
    if x1 - x0 < 64 or y1 - y0 < 64:
        return None

    s = _sess(session)
    tsS = str(ts)
    base = (f"{BASE}/imagery/{tsS[0:4]}/{tsS[4:6]}/{tsS[6:8]}/"
            f"{sat}---full_disk/{product}/{tsS}/{zoom:02d}")
    tx0, tx1 = x0 // tile_px, (x1 - 1) // tile_px
    ty0, ty1 = y0 // tile_px, (y1 - 1) // tile_px
    canvas = PILImage.new("RGB", ((tx1 - tx0 + 1) * tile_px,
                                  (ty1 - ty0 + 1) * tile_px), (0, 0, 0))
    got = 0
    want = (tx1 - tx0 + 1) * (ty1 - ty0 + 1)
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            try:
                r = s.get(f"{base}/{ty:03d}_{tx:03d}.png", timeout=timeout,
                          allow_redirects=True)
                if r.status_code != 200 or not r.headers.get(
                        "Content-Type", "").startswith("image"):
                    continue
                im = PILImage.open(io.BytesIO(r.content)).convert("RGB")
                if im.size[0] != tile_px:
                    # Wrong tile size means the whole grid maths is off and the
                    # crop would be silently mis-registered. Refuse it.
                    log.warning("slider: %s tile is %dpx, table says %d -- "
                                "refusing rather than mis-registering",
                                sat, im.size[0], tile_px)
                    return None
                canvas.paste(im, ((tx - tx0) * tile_px, (ty - ty0) * tile_px))
                got += 1
            except Exception:                                 # noqa: BLE001
                continue
    if got < want:                       # a half-written timeslot -> try an older one
        log.info("slider: %s %s %s z%d only %d/%d tiles", sat, product, tsS, zoom,
                 got, want)
        return None
    return canvas.crop((x0 - tx0 * tile_px, y0 - ty0 * tile_px,
                        x1 - tx0 * tile_px, y1 - ty0 * tile_px))


def storm_frames(lat, lon, product=IR_PRODUCT, n_frames=2, gap_h=3.0,
                 max_age_h=2.0, half_km=650.0, zoom=3, session=None,
                 timeout=25, sat=None, basin=None):
    """[{image, product, product_date, platform, label, age_hours}], oldest first.

    The newest usable timeslot, plus one about `gap_h` back for the convective
    trend (nearest available, and only kept if it really lands 1-8 h behind the
    newest -- the same window _geo_pair enforces, so a trend is never quoted off
    two frames minutes apart). Returns [] rather than raising on anything missing.
    """
    pick = (sat, SATELLITES[sat][2], 0.0) if sat in SATELLITES else \
        pick_satellite(lat, lon, basin=basin)
    if not pick:
        log.info("slider: no satellite covers %.1f,%.1f", lat, lon)
        return []
    slug, label, view = pick
    product = resolve_product(slug, product)
    times = latest_times(slug, product, session=session, timeout=timeout)
    if not times:
        return []
    now = _dt.datetime.now(_dt.timezone.utc)

    newest = None
    for ts in times[:6]:                       # walk back over half-written slots
        age = (now - ts_to_dt(ts)).total_seconds() / 3600.0
        if age > max_age_h:
            break
        im = crop_frame(slug, product, ts, lat, lon, half_km=half_km, zoom=zoom,
                        session=session, timeout=timeout)
        if im is not None:
            newest = (ts, im, age)
            break
    if newest is None:
        log.info("slider: no usable %s frame for %s within %.1f h",
                 product, slug, max_age_h)
        return []

    out = []
    if n_frames > 1:
        target = ts_to_dt(newest[0]) - _dt.timedelta(hours=gap_h)
        for ts in sorted(times, key=lambda t: abs((ts_to_dt(t) - target).total_seconds())):
            gap = (ts_to_dt(newest[0]) - ts_to_dt(ts)).total_seconds() / 3600.0
            if not (1.0 <= gap <= 8.0):
                continue
            im = crop_frame(slug, product, ts, lat, lon, half_km=half_km,
                            zoom=zoom, session=session, timeout=timeout)
            if im is not None:
                out.append({"image": im, "product": product,
                            "product_date": ts_to_dt(ts).strftime("%Y-%m-%dT%H:%M:%S"),
                            "platform": slug, "label": label,
                            "age_hours": round((now - ts_to_dt(ts)).total_seconds() / 3600.0, 2)})
                break
    out.append({"image": newest[1], "product": product,
                "product_date": ts_to_dt(newest[0]).strftime("%Y-%m-%dT%H:%M:%S"),
                "platform": slug, "label": label,
                "age_hours": round(newest[2], 2), "view_angle_deg": round(view, 1)})
    return out
