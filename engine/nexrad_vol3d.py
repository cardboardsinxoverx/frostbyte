#!/usr/bin/env python3
"""FrostByte 3D radar volume: one Level II volume scan gridded into a box of
voxels, drawn in the browser.

GR2Analyst's volume explorer is the reference: every tilt the radar scanned,
stacked into a 3D picture you can turn, cut open and read. Python does the
meteorology and the geometry here -- which cut, where each beam sits over the
curved earth, how two tilts blend between them -- and hands the browser
nothing but a uint8 cube, the color table and the map. The page
(gui_web/radar_volume.html) ray-marches that cube in WebGL2: volume, isosurface
and max-projection looks, a threshold, vertical stretch and a cutaway, all
without asking Python again ([[mesoanalysis-data-not-pictures]]).

Resources, which are the point of the design:
  * the volume is fetched once into nexrad_l2's cache (one file per volume,
    shared with the pane), whole this time -- 5-15 MB for a stormy VCP 215;
  * one cut of one moment is decoded at a time and quantized straight to the
    cube's uint8 scale, so the decode never holds more than a sweep of floats;
  * the grid is capped (MAX_VOXELS, 16 M by default, FB_VOL3D_MAX_VOXELS to
    change it): about 450 x 450 x 78 -- 0.66 km columns in the 300 km box,
    about a super-res radial's width at 75 km -- zlib-packed into the page
    (~2.3 MB for a stormy volume). It was 4 M (1.33 km) until 2026-09-28;
    the returns read blurred, and the max-pooled coarse grid also fattened
    the cores (KBIS 00:41Z: 544 km3 at 50 dBZ against 328 on the fine grid,
    the same 64-65 dBZ peak);
  * a baked page is cached per (volume, moment, radius) and reopened as is.

Gridding. A voxel's center is turned into the radar's own coordinates -- slant
range, azimuth, elevation -- over a 4/3-earth (Doviak & Zrnic 2.28), and read
from the two tilts that bracket its elevation, weighted by how far it sits
between them: GR's "interpolated" volume rather than stacked beam slabs.
Reflectivity treats a gate with no echo as the scale's floor, so an echo's edge
tapers between tilts and an isosurface closes there, not at a tilt. The other
moments cannot average with nothing (half a velocity is not a velocity), so a
voxel with only one bracketing gate valid takes it when it is the nearer one.
Past half a beam (HALF_BEAM) under the lowest tilt or over the highest there
is no data, so the cone of silence over the radar stays empty.

CLI (the GUI's lane):
    nexrad_vol3d.py KTLX [--moment REF] [--radius 150] [--volume PATH] [--out F]
prints VOL3D_STEP <text> as it goes, then VOL3D_PAGE <path> or VOL3D_ERROR <why>.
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
import argparse
import base64
import contextlib
import json
import logging
import math
import os
import sys
import time
import zlib

import numpy as np

import nexrad_l2

log = logging.getLogger("nexrad_vol3d")

# --------------------------------------------------------------------------
# The cube's scale. Code 0 is no data; codes 1..255 run linearly from lo to
# hi, so the page turns a code back into a value with one multiply and the
# GPU's trilinear filter on codes IS a filter on values. Velocity and width
# are in knots, as the pane draws them.
# --------------------------------------------------------------------------
SCALES = {
    #        lo      hi     unit     default threshold
    "REF": (-30.0, 97.0, "dBZ", 20.0),
    "VEL": (-127.0, 127.0, "kt", 30.0),
    "SW": (0.0, 40.0, "kt", 8.0),
    "ZDR": (-4.0, 8.0, "dB", 1.0),
    "RHO": (0.20, 1.05, "", 0.80),
    "KDP": (-2.0, 10.0, "°/km", 1.0),
    "PHI": (0.0, 360.0, "°", 60.0),
}
MOMENTS = tuple(SCALES)
MS_TO_KT = 1.0 / 0.514444

RADII = (60, 100, 150, 230)       # km, what the window offers
DEFAULT_RADIUS = 150
TOP_KM = 20.0                     # the box's lid, km above sea level
DZ_KM = 0.25
MIN_DXY_KM = 0.25                 # finer than a gate buys nothing
MAX_VOXELS = int(os.environ.get("FB_VOL3D_MAX_VOXELS", "16000000"))
EARTH_KM = 6371.0
AE_KM = EARTH_KM * 4.0 / 3.0      # the standard-refraction effective earth
HALF_BEAM = 0.5                   # deg: the WSR-88D beam is ~0.95 wide
ROWS = 720                        # every sweep on the super-res azimuth grid

TEMPLATE_NAME = "radar_volume.html"
PLACEHOLDER = "__FB_VOL3D_DATA__"
KEEP_PAGES = 12                   # baked pages kept per site
CREDIT = "NOAA NEXRAD Level II via Unidata / AWS Open Data"


class NoVolume(RuntimeError):
    """Nothing to grid: no volume listed, or none held the moment."""


# --------------------------------------------------------------------------
# The grid
# --------------------------------------------------------------------------
def grid_shape(radius_km, z0_km, top_km=TOP_KM, max_voxels=None):
    """(n, nz, dxy, dz): n x n columns over [-radius, radius] km, nz levels
    of dz from z0 (the ground at the radar) to the lid, n x n x nz under
    the cap. The vertical keeps its 250 m (echo tops are read in the
    vertical); the horizontal gives."""
    cap = int(max_voxels or MAX_VOXELS)
    depth = max(2.0, float(top_km) - float(z0_km))
    nz = max(8, int(math.ceil(depth / DZ_KM)))
    n = int(math.floor(math.sqrt(cap / nz)))
    n = min(n, int(math.ceil(2.0 * radius_km / MIN_DXY_KM)))
    n = max(16, n - (n % 2))
    return n, nz, 2.0 * radius_km / n, depth / nz


def beam_coords(s_km, z_km, h0_km):
    """(slant range km, elevation deg) of points `s_km` along the ground
    from the radar and `z_km` above sea level, the radar's feedhorn at
    `h0_km`, over the 4/3 earth. Arrays broadcast."""
    theta = np.asarray(s_km, dtype=np.float64) / AE_KM
    r1 = AE_KM + np.asarray(z_km, dtype=np.float64)
    dx = r1 * np.sin(theta)
    dy = r1 * np.cos(theta) - (AE_KM + h0_km)
    return np.hypot(dx, dy), np.degrees(np.arctan2(dy, dx))


def beam_height(r_km, el_deg, h0_km):
    """Height above sea level of the beam center at slant range `r_km` and
    elevation `el_deg` (Doviak & Zrnic 2.28a). beam_coords' inverse."""
    e = np.radians(el_deg)
    a = AE_KM + h0_km
    return np.sqrt(r_km ** 2 + a ** 2 + 2.0 * r_km * a * np.sin(e)) - AE_KM


def to_codes(values, moment):
    """float32 values (NaN = no data) in the moment's unit -> uint8 codes."""
    lo, hi = SCALES[moment][:2]
    v = np.asarray(values, dtype=np.float32)
    ok = np.isfinite(v)
    out = np.zeros(v.shape, dtype=np.uint8)
    q = np.rint((v[ok] - lo) * (254.0 / (hi - lo))) + 1.0
    out[ok] = np.clip(q, 1, 255).astype(np.uint8)
    return out


def code_values(moment):
    """float32[256]: the value each code stands for (code 0 is NaN)."""
    lo, hi = SCALES[moment][:2]
    v = lo + (np.arange(256, dtype=np.float32) - 1.0) * ((hi - lo) / 254.0)
    v[0] = np.nan
    return v


class _Tilt:
    """One sweep, quantized and laid on ROWS azimuth rows, with its gates
    pooled to about the grid's spacing."""
    __slots__ = ("el", "codes", "g0", "dg", "t0", "t1", "tilt")

    def __init__(self, sw, moment, dxy_km):
        v = sw.values()
        if moment in ("VEL", "SW"):
            v = v * np.float32(MS_TO_KT)
        codes = to_codes(v, moment)
        del v
        rows = codes.shape[0]
        if rows != ROWS:
            codes = np.repeat(codes, ROWS // rows, axis=0) if ROWS % rows == 0 \
                else codes[(np.arange(ROWS) * rows) // ROWS]
        # Pool the gates to the grid: at 1.3 km columns a voxel covers five
        # 250 m gates, and the nearest one alone would alias a core away.
        # Reflectivity keeps the strongest (GR's look); the others keep the
        # one farthest from the scale's middle, so a couplet's peaks survive.
        f = max(1, int(dxy_km / max(sw.gate_km, 1e-3) / 1.5))
        g0, dg = float(sw.first_gate_km), float(sw.gate_km)
        if f > 1:
            ng = codes.shape[1] // f
            blk = codes[:, :ng * f].reshape(ROWS, ng, f)
            if moment == "REF":
                codes = blk.max(axis=2)
            else:
                dev = np.abs(blk.astype(np.int16) - 128)
                dev[blk == 0] = -1
                pick = dev.argmax(axis=2)
                codes = np.take_along_axis(blk, pick[..., None], 2)[..., 0]
            g0 = g0 + (f - 1) * dg / 2.0
            dg = dg * f
        self.codes = np.ascontiguousarray(codes)
        self.g0, self.dg = g0, dg
        self.el = float(sw.elevation)
        self.tilt = float(sw.tilt)
        self.t0, self.t1 = sw.t0, sw.t1


def grid_tilts(tilts, moment, radius_km, h0_km, z0_km, n, nz, dxy, dz):
    """uint8 [nz, n, n] (z up, then north, then east) from `tilts`
    (_Tilt, any order), GR's interpolated volume. See the module note."""
    tilts = sorted(tilts, key=lambda t: t.el)
    k_n = len(tilts)
    elevs = np.array([t.el for t in tilts], dtype=np.float64)
    ng = np.array([t.codes.shape[1] for t in tilts], dtype=np.int64)
    g0 = np.array([t.g0 for t in tilts], dtype=np.float64)
    dg = np.array([t.dg for t in tilts], dtype=np.float64)
    width = int(ng.max())
    cube = np.zeros((k_n, ROWS, width), dtype=np.uint8)
    for k, t in enumerate(tilts):
        cube[k, :, :t.codes.shape[1]] = t.codes
    flat = cube.reshape(-1)

    c = (np.arange(n, dtype=np.float64) + 0.5) * dxy - radius_km
    xx, yy = np.meshgrid(c, c)                 # [north, east]
    s = np.hypot(xx, yy)
    az = np.degrees(np.arctan2(xx, yy)) % 360.0
    row = (az / (360.0 / ROWS)).astype(np.int64) % ROWS
    inside = s <= radius_km * math.sqrt(2.0) + dxy
    out = np.zeros((nz, n, n), dtype=np.uint8)
    lo_e = elevs[0] - HALF_BEAM
    hi_e = elevs[-1] + HALF_BEAM

    def sample(kk, r):
        gate = np.rint((r - g0[kk]) / dg[kk]).astype(np.int64)
        ok = (gate >= 0) & (gate < ng[kk])
        idx = (kk * ROWS + row) * width + np.clip(gate, 0, width - 1)
        return np.where(ok, flat[idx], 0).astype(np.float32)

    for iz in range(nz):
        z = z0_km + (iz + 0.5) * dz
        r, e = beam_coords(s, z, h0_km)
        live = inside & (e >= lo_e) & (e <= hi_e)
        if not live.any():
            continue
        k = np.searchsorted(elevs, e, side="right") - 1
        kl = np.clip(k, 0, k_n - 1)
        ku = np.clip(k + 1, 0, k_n - 1)
        span = elevs[ku] - elevs[kl]
        frac = np.where(span > 0, (e - elevs[kl]) / np.where(span > 0, span, 1),
                        0.0).astype(np.float32)
        frac = np.clip(frac, 0.0, 1.0)
        a = sample(kl, r)
        b = sample(ku, r)
        if moment == "REF":
            v = a + (b - a) * frac
            v[v < 1.0] = 0.0
        else:
            both = (a > 0) & (b > 0)
            v = np.where(both, a + (b - a) * frac, 0.0)
            v = np.where((a > 0) & (b == 0) & (frac < 0.5), a, v)
            v = np.where((b > 0) & (a == 0) & (frac >= 0.5), b, v)
        v[~live] = 0.0
        out[iz] = np.clip(np.rint(v), 0, 255).astype(np.uint8)
    return out


# --------------------------------------------------------------------------
# The volume
# --------------------------------------------------------------------------
def distinct_cuts(vol, moment):
    """[(el_num, nominal angle)] for `moment`, one per angle the VCP scans,
    lowest first: the SAILS/MESO-SAILS repeats of 0.5 are one tilt (the
    earliest, choose_cut's rule), and a split cut is the half that carries
    the moment best."""
    idx = vol.index()
    seen, out = set(), []
    for _el, ang, _kind in vol.tilts():
        key = round(float(ang), 1)
        if key in seen:
            continue
        seen.add(key)
        el = nexrad_l2.choose_cut(idx, moment, ang)
        if el is not None and all(e != el for e, _ in out):
            out.append((el, float(ang)))
    return out


def pick_volume(icao, session=None, say=None):
    """The newest COMPLETE volume at `icao` (fetched whole into the cache),
    or the newest partial one when no complete one can be had. A volume
    still being scanned has no tops yet, and a 3D picture of it would read
    as storms without tops."""
    refs = nexrad_l2.recent_volumes(icao, 3, session=session)
    if not refs:
        raise NoVolume(f"no Level II volumes listed for {icao}")
    partial = None
    for ref in reversed(refs):
        vol = nexrad_l2.Volume(ref)
        if say:
            say(f"fetching {ref.valid:%H:%M:%S}Z volume")
        idx = vol.fetch(session=session)
        if idx.get("complete"):
            return vol
        partial = partial or vol
    return partial


def read_tilts(vol, moment, dxy_km, say=None):
    """[_Tilt] of every distinct cut of `moment`, decoded one at a time."""
    tilts = []
    cuts = distinct_cuts(vol, moment)
    for i, (el, ang) in enumerate(cuts):
        if say:
            say(f"decoding tilt {i + 1}/{len(cuts)} ({ang:.1f}°)")
        sw = vol.read_cut(el, moment)
        if sw is None:
            continue
        tilts.append(_Tilt(sw, moment, dxy_km))
        del sw
    return tilts


def site_of(vol, sweep_like=None):
    """(lat, lon, feedhorn km MSL) of the volume's radar."""
    sw = sweep_like
    if sw is None:
        for el, _a in distinct_cuts(vol, "REF")[:1]:
            sw = vol.read_cut(el, "REF")
    if sw is None or not np.isfinite(sw.lat):
        raise NoVolume("the volume carries no site position")
    return float(sw.lat), float(sw.lon), float(sw.alt_m) / 1000.0


def build(vol, moment="REF", radius_km=DEFAULT_RADIUS, max_voxels=None,
          say=None, with_map=True):
    """The page payload (a JSON-ready dict) for one volume and moment."""
    moment = moment.upper()
    if moment not in SCALES:
        raise ValueError(f"no 3D scale for {moment}")
    cuts = distinct_cuts(vol, moment)
    if not cuts:
        raise NoVolume(f"this volume has no {moment} cuts")
    first = vol.read_cut(cuts[0][0], moment)
    if first is None:
        raise NoVolume(f"the volume's lowest {moment} cut is not complete")
    lat, lon, h0 = site_of(vol, first)
    icao = first.icao or (vol.ref.icao if vol.ref else "")
    vcp = first.vcp
    del first
    z0 = max(0.0, math.floor((h0 - 0.03) / DZ_KM) * DZ_KM)
    n, nz, dxy, dz = grid_shape(radius_km, z0, max_voxels=max_voxels)
    t_start = time.monotonic()
    tilts = read_tilts(vol, moment, dxy, say=say)
    if not tilts:
        raise NoVolume(f"no {moment} tilt could be decoded")
    if say:
        say(f"gridding {n}×{n}×{nz}")
    codes = grid_tilts(tilts, moment, radius_km, h0, z0, n, nz, dxy, dz)
    log.info("gridded %s %s in %.1f s", icao, moment,
             time.monotonic() - t_start)
    lo, hi, unit, thr = SCALES[moment]
    valid = min(t.t0 for t in tilts)
    ended = max(t.t1 for t in tilts)
    meta = {
        "icao": icao, "moment": moment,
        "title": nexrad_l2.MOMENT_TITLES.get(moment, moment),
        "unit": unit, "lo": lo, "hi": hi, "threshold": thr,
        "vcp": int(vcp or 0),
        "valid": valid.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ended": ended.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tilts": [round(t.el, 2) for t in sorted(tilts, key=lambda t: t.el)],
        # the VCP's tilts; more than were scanned in a complete volume is
        # AVSET ending it early over an echo-free top
        "planned": len(cuts),
        "complete": bool(vol.index().get("complete")),
        "lat": round(lat, 5), "lon": round(lon, 5), "h0_km": round(h0, 3),
        "z0_km": z0, "top_km": TOP_KM, "radius_km": float(radius_km),
        "n": n, "nz": nz, "dxy": dxy, "dz": dz,
        "credit": CREDIT, "site": _site_name(icao),
        "filter": "linear" if moment == "REF" else "nearest",
    }
    payload = {"meta": meta, "lut": lut_hex(moment),
               "volume": base64.b64encode(
                   zlib.compress(codes.tobytes(), 6)).decode("ascii")}
    if with_map:
        if say:
            say("map")
        payload["map"] = map_layers(lat, lon, radius_km)
    return payload


def _site_name(icao):
    try:
        import nexrad_sites
        row = nexrad_sites.SITES.get(icao)
        if row:
            return f"{row[0]}, {row[1]}"
    except Exception:                                    # noqa: BLE001
        pass
    return ""


# --------------------------------------------------------------------------
# Colors: the pane's own table (radar_nexrad.product_style), evaluated once
# per code, so a 40 dBZ voxel is the 40 dBZ color of the scan beside it.
# --------------------------------------------------------------------------
def lut_hex(moment):
    """768 hex digits' worth: 256 RGB triplets, code 0 black."""
    vals = code_values(moment)
    rgb = np.zeros((256, 3), dtype=np.uint8)
    try:
        import radar_nexrad
        st = radar_nexrad.product_style(nexrad_l2.make_code(moment, 0.5))
        cmap, norm = st["cmap"], st["norm"]
        rgba = cmap(norm(np.ma.masked_invalid(vals[1:])))
        rgb[1:] = np.clip(np.asarray(rgba)[:, :3] * 255.0 + 0.5, 0, 255)
        # Under the table's first bound the pane draws nothing; the cube has
        # no "nothing" but code 0, so those codes take the first color and
        # the page's threshold is what hides them.
        first = np.asarray(cmap(0.0))[:3]
        under = vals[1:] < st["bounds"][0]
        rgb[1:][under] = np.clip(first * 255.0 + 0.5, 0, 255)
    except Exception as e:                               # noqa: BLE001
        log.warning("no pane color table for %s (%s); gray ramp", moment, e)
        g = np.linspace(40, 255, 255).astype(np.uint8)
        rgb[1:] = g[:, None]
    return rgb.tobytes().hex()


# --------------------------------------------------------------------------
# The map under the box: state lines, coasts, counties and towns, in km east
# and north of the radar (azimuthal equidistant, which is what a radar's
# ground range is), packed as Int16 in 50 m units.
# --------------------------------------------------------------------------
MAP_UNIT_KM = 0.05
_SEP = -32768


def aeqd_km(lat0, lon0, lats, lons):
    """(x east, y north) km of points from (lat0, lon0), spherical AEQD."""
    p0, l0 = math.radians(lat0), math.radians(lon0)
    p = np.radians(np.asarray(lats, dtype=np.float64))
    dl = np.radians(np.asarray(lons, dtype=np.float64)) - l0
    cosc = np.clip(math.sin(p0) * np.sin(p)
                   + math.cos(p0) * np.cos(p) * np.cos(dl), -1.0, 1.0)
    c = np.arccos(cosc)
    k = np.where(c > 1e-12, c / np.where(np.sin(c) == 0, 1, np.sin(c)), 1.0)
    x = EARTH_KM * k * np.cos(p) * np.sin(dl)
    y = EARTH_KM * k * (math.cos(p0) * np.sin(p)
                        - math.sin(p0) * np.cos(p) * np.cos(dl))
    return x, y


def pack_lines(lines, lat0, lon0, radius_km):
    """[(lons, lats), ...] -> base64 Int16 x,y pairs, runs split where they
    leave the box and separated by a (-32768, -32768) pair."""
    lim = radius_km * 1.02
    out = []
    for lons, lats in lines:
        lons = np.asarray(lons, dtype=np.float64)
        lats = np.asarray(lats, dtype=np.float64)
        if lons.size < 2:
            continue
        # A cheap degree box first: most of the country is nowhere near.
        dlat = lim / 111.0
        dlon = lim / (111.0 * max(0.2, math.cos(math.radians(lat0))))
        near = (np.abs(lats - lat0) <= dlat + 0.2) & \
               (np.abs(((lons - lon0 + 180) % 360) - 180) <= dlon + 0.2)
        if not near.any():
            continue
        x, y = aeqd_km(lat0, lon0, lats, lons)
        ok = (np.abs(x) <= lim) & (np.abs(y) <= lim)
        if not ok.any():
            continue
        # runs of consecutive in-box points
        edges = np.flatnonzero(np.diff(np.concatenate(([0], ok.view(np.int8),
                                                       [0]))))
        for a, b in zip(edges[::2], edges[1::2]):
            if b - a < 2:
                continue
            seg = np.stack([x[a:b], y[a:b]], axis=1) / MAP_UNIT_KM
            out.append(np.rint(seg).astype(np.int16))
            out.append(np.array([[_SEP, _SEP]], dtype=np.int16))
    if not out:
        return ""
    return base64.b64encode(np.concatenate(out).astype("<i2").tobytes()) \
        .decode("ascii")


def _npz_lines(fname):
    import fb_pickmap_geo
    return fb_pickmap_geo._load_lines_npz(fname) or ()


def _feature_lines(feat, lat0, lon0, radius_km):
    """Polygon outlines of a cartopy-style feature near the radar, as
    (lons, lats) runs."""
    import shapely.geometry as sg
    dlat = radius_km / 111.0 + 0.3
    dlon = radius_km / (111.0 * max(0.2, math.cos(math.radians(lat0)))) + 0.3
    box = sg.box(lon0 - dlon, lat0 - dlat, lon0 + dlon, lat0 + dlat)
    out = []
    for geom in feat.intersecting_geometries(
            (lon0 - dlon, lon0 + dlon, lat0 - dlat, lat0 + dlat)):
        for poly in getattr(geom, "geoms", [geom]):
            ring = getattr(poly, "exterior", None)
            if ring is None or not poly.intersects(box):
                continue
            xs, ys = ring.coords.xy
            out.append((np.asarray(xs), np.asarray(ys)))
    return out


def _state_lines(lat0, lon0, radius_km):
    """State outlines: cartopy's 10m STATES, which the pane draws; the baked
    ne_10m_admin_1_lines (shared polygon edges since 2026-10-02, river
    borders included) is the fallback without cartopy."""
    try:
        import cartopy.feature as cfeature
        return _feature_lines(cfeature.STATES.with_scale("10m"),
                              lat0, lon0, radius_km)
    except Exception as e:                               # noqa: BLE001
        log.info("no cartopy states (%s); baked lines", e)
        return _npz_lines("ne_10m_admin_1_lines.npz")


def _county_lines(lat0, lon0, radius_km):
    """County outlines near the radar off metpy's USCOUNTIES (the pane's own
    county source), as (lons, lats) runs. Best effort: () without it."""
    try:
        from metpy.plots import USCOUNTIES
        return _feature_lines(
            USCOUNTIES.with_scale("5m" if radius_km > 120 else "500k"),
            lat0, lon0, radius_km)
    except Exception as e:                               # noqa: BLE001
        log.info("no county lines (%s)", e)
        return ()


def towns(lat0, lon0, radius_km, limit=60):
    """[[name, x km, y km, pop]] -- the biggest places in the box, thinned
    so no two sit closer than a twelfth of the radius."""
    try:
        import fb_sources
        path = os.path.join(fb_sources.ROOT, "catalogs", "nexrad_towns.npz")
        with np.load(path) as z:
            name, lat, lon, pop = z["name"], z["lat"], z["lon"], z["pop"]
    except Exception as e:                               # noqa: BLE001
        log.info("no towns (%s)", e)
        return []
    dlat = radius_km / 111.0
    near = np.abs(lat - lat0) <= dlat
    if not near.any():
        return []
    name, lat, lon, pop = name[near], lat[near], lon[near], pop[near]
    x, y = aeqd_km(lat0, lon0, lat, lon)
    ok = (np.abs(x) <= radius_km) & (np.abs(y) <= radius_km)
    order = np.argsort(-pop[ok])
    xs, ys, ns, ps = x[ok][order], y[ok][order], name[ok][order], pop[ok][order]
    gap = radius_km / 12.0
    out = []
    for i in range(len(xs)):
        if any((xs[i] - t[1]) ** 2 + (ys[i] - t[2]) ** 2 < gap * gap
               for t in out):
            continue
        out.append([str(ns[i]), round(float(xs[i]), 2),
                    round(float(ys[i]), 2), int(ps[i])])
        if len(out) >= limit:
            break
    return out


def map_layers(lat0, lon0, radius_km):
    return {
        "unit_km": MAP_UNIT_KM,
        "states": pack_lines(_state_lines(lat0, lon0, radius_km),
                             lat0, lon0, radius_km),
        "coast": pack_lines(_npz_lines("ne_10m_coastline.npz"),
                            lat0, lon0, radius_km),
        "counties": pack_lines(_county_lines(lat0, lon0, radius_km),
                               lat0, lon0, radius_km),
        "towns": towns(lat0, lon0, radius_km),
        "towns_credit": "GeoNames (CC BY 4.0)",
    }


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------
def template_path():
    return os.path.join(_fb_sources.ROOT, "gui_web", TEMPLATE_NAME)


def write_page(payload, out_path, template=None):
    """Bake `payload` into the viewer and write it (atomically: the GUI may
    be reading the last one)."""
    with open(template or template_path(), encoding="utf-8") as f:
        html = f.read()
    if PLACEHOLDER not in html:
        raise ValueError(f"{TEMPLATE_NAME} has no {PLACEHOLDER} placeholder")
    blob = json.dumps(payload, allow_nan=False, separators=(",", ":")) \
        .replace("</", "<\\/")
    html = html.replace(PLACEHOLDER, blob)
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    tmp = f"{out_path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp, out_path)
    return out_path


def page_dir(icao):
    import fb_paths
    return os.path.join(fb_paths.CACHE_DIR, "nexrad_vol3d", icao.upper())


_VIEWER_TAG = None


def viewer_tag(template=None):
    """Eight hex digits of the viewer template's hash. A baked page carries
    the viewer it was baked with, so the tag is in its name: a changed
    viewer bakes new pages instead of reopening old ones."""
    global _VIEWER_TAG
    if template is None and _VIEWER_TAG is not None:
        return _VIEWER_TAG
    import hashlib
    with open(template or template_path(), "rb") as f:
        tag = hashlib.sha1(f.read()).hexdigest()[:8]
    if template is None:
        _VIEWER_TAG = tag
    return tag


def page_path(vol, moment, radius_km, root=None):
    """Where the baked page for (volume, moment, radius, viewer) lives. A
    partial volume's page is named for how far the radar had got, so the
    complete volume later gets a page of its own."""
    idx = vol.index()
    stem = os.path.basename(vol.path)
    tag = "" if idx.get("complete") else f"_p{len(idx.get('cuts', {}))}"
    d = root or page_dir(stem[:4])
    return os.path.join(d, f"{stem}{tag}_{moment}_R{int(radius_km)}"
                           f"_{viewer_tag()}.html")


def prune_pages(icao, keep=KEEP_PAGES, protect=()):
    d = page_dir(icao)
    with contextlib.suppress(OSError):
        names = sorted(n for n in os.listdir(d) if n.endswith(".html"))
        for n in names[:-keep]:
            p = os.path.join(d, n)
            if p not in protect:
                with contextlib.suppress(OSError):
                    os.remove(p)
        now = time.time()
        for n in os.listdir(d):
            if n.endswith(".tmp"):
                p = os.path.join(d, n)
                with contextlib.suppress(OSError):
                    if now - os.path.getmtime(p) > 600:
                        os.remove(p)


def _say(tag, *parts):
    print(tag, *parts, flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("icao", help="WSR-88D site, e.g. KTLX")
    ap.add_argument("--moment", default="REF", choices=MOMENTS)
    ap.add_argument("--radius", type=float, default=DEFAULT_RADIUS,
                    help="half-width of the box, km")
    ap.add_argument("--volume", help="a Level II file to grid instead of the "
                    "newest volume on AWS")
    ap.add_argument("--out", help="write the page here (default: the cache)")
    ap.add_argument("--max-voxels", type=int, default=None)
    ap.add_argument("--force", action="store_true",
                    help="rebuild a page already baked")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s",
                        stream=sys.stderr)
    icao = a.icao.upper()
    radius = max(20.0, min(300.0, float(a.radius)))
    say = lambda text: _say("VOL3D_STEP", text)          # noqa: E731
    try:
        if a.volume:
            vol = nexrad_l2.Volume(path=a.volume)
        else:
            say("listing volumes")
            vol = pick_volume(icao, say=say)
        out = a.out or page_path(vol, a.moment, radius)
        if not a.force and os.path.exists(out):
            _say("VOL3D_PAGE", out)
            return 0
        payload = build(vol, a.moment, radius, max_voxels=a.max_voxels,
                        say=say)
        write_page(payload, out)
        if not a.out:
            prune_pages(icao, protect=(out,))
            nexrad_l2.prune(icao, protect=(os.path.basename(vol.path),))
        _say("VOL3D_PAGE", out)
        return 0
    except nexrad_l2.L2Unreachable as e:
        _say("VOL3D_ERROR", str(e))
    except NoVolume as e:
        _say("VOL3D_ERROR", str(e))
    except Exception as e:                               # noqa: BLE001
        log.exception("3D volume failed")
        _say("VOL3D_ERROR", f"{type(e).__name__}: {e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
