"""nexrad_nowcast.py -- FrostByte's radar nowcast: the newest reflectivity
scan carried forward on the motion the last few scans show.

The broadcast "future radar", made honestly: no growth, no decay, no
model -- extrapolation of what is on the scope right now. Evan's radar
list (2026-09-30), item eight, with the caveat he was given: it says where
what exists will be, and nothing about a cell that has not formed yet.

  1. GRID. Each Level III reflectivity scan (radar_nexrad.read_level3's
     radial dict) is sampled onto a GRID_KM Cartesian grid, GRID_HALF_KM
     either side of the radar, by nearest gate.
  2. MOTION. Between consecutive scans, phase correlation block by block
     (BLOCK_PX square, STRIDE_PX apart; skimage.registration) where both blocks hold echo (ECHO_FRAC of gates
     at ECHO_DBZ or more). A block's vector past MAX_KMMIN is dropped as
     a mismatch. Each block's vector is weighted by the echo under the
     window's middle (a storm crossing a block's edge reads low), the
     field is smoothed on those weights, blocks far from echo take the
     mean, and the pairs are averaged with the newest counted twice.
  3. ADVECT. Semi-Lagrangian: each lead's grid reads the newest scan at
     the point the flow carries back to it (scipy map_coordinates).
  4. BACK TO POLAR. Each lead's grid is sampled on a 0.5 deg x 1 km polar
     grid and handed to render_ppi as a radial dict, its bar naming the
     lead, the scans used and the mean motion.

    nowcast(scans)           [(valid, radial)] -> ([(valid, radial)], info)
    to_grid / motion_field / advect / to_radial   the steps, for tests

Qt-free and matplotlib-free.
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
import logging
import math
from datetime import timedelta

import numpy as np

log = logging.getLogger("nexrad_nowcast")

GRID_KM = 1.0
GRID_HALF_KM = 230.0
BLOCK_PX = 96
STRIDE_PX = 32
ECHO_DBZ = 20.0
ECHO_FRAC = 0.04
MAX_KMMIN = 2.5              # ~80 kt: past this a block matched noise
FILL_DBZ = -32.0             # no echo, on the grid
FLOOR_DBZ = 5.0              # under this a nowcast gate is left blank
LEADS_MIN = tuple(range(5, 61, 5))
SCANS = 5                    # the newest this many scans go in
KT_PER_KMMIN = 60.0 / 1.852


def _n():
    return int(round(2 * GRID_HALF_KM / GRID_KM))


def to_grid(radial):
    """A radial dict (az edges deg, rng edges km, masked data) on the
    Cartesian grid: float32 [N, N], x east and y north from the radar at
    the centre, FILL_DBZ where the scan has nothing."""
    n = _n()
    az = np.asarray(radial["az"], dtype=float)
    rng = np.asarray(radial["rng"], dtype=float)
    data = np.ma.filled(np.ma.asarray(radial["data"], dtype=np.float32),
                        np.nan)
    c = (np.arange(n) + 0.5) * GRID_KM - GRID_HALF_KM
    x, y = np.meshgrid(c, c)
    y = -y                                          # row 0 is north
    r = np.hypot(x, y)
    a = np.degrees(np.arctan2(x, y)) % 360.0
    # Gates: the scan's own edges (its az may start anywhere and be
    # irregular): searchsorted along the range edges; az by the row whose
    # span holds it.
    gi = np.searchsorted(rng, r, side="right") - 1
    az0 = az[:-1] % 360.0
    order = np.argsort(az0)
    ai = np.searchsorted(az0[order], a, side="right") - 1
    ai = order[np.clip(ai, 0, len(order) - 1)]
    ok = (gi >= 0) & (gi < data.shape[1]) & (r <= rng[-1])
    out = np.full((n, n), FILL_DBZ, dtype=np.float32)
    vals = data[ai[ok], gi[ok]]
    out[ok] = np.where(np.isfinite(vals), vals, FILL_DBZ)
    return out


def _pair_motion(older, newer, dt_min):
    """(u, v) km/min on the grid from one pair, or None when nothing in
    them moves (no block with echo in both). Each block's vector is
    weighted by the echo under a Hann window's middle: a block the storm
    only crosses the edge of reads low, and the block it sits in the
    middle of is the one to believe. (The correlation itself is not
    windowed: a window shrinks a broad echo's shift toward zero.)"""
    from skimage.registration import phase_cross_correlation
    from scipy import ndimage
    n = older.shape[0]
    starts = list(range(0, n - BLOCK_PX + 1, STRIDE_PX))
    nb = len(starts)
    win = np.outer(np.hanning(BLOCK_PX), np.hanning(BLOCK_PX)).astype(
        np.float32)
    bu = np.zeros((nb, nb))
    bv = np.zeros((nb, nb))
    bw = np.zeros((nb, nb))
    for i, y0 in enumerate(starts):
        for j, x0 in enumerate(starts):
            a = older[y0:y0 + BLOCK_PX, x0:x0 + BLOCK_PX]
            b = newer[y0:y0 + BLOCK_PX, x0:x0 + BLOCK_PX]
            ea, eb = (a >= ECHO_DBZ).mean(), (b >= ECHO_DBZ).mean()
            if ea < ECHO_FRAC or eb < ECHO_FRAC:
                continue
            ca, cb = np.clip(a, 0.0, None), np.clip(b, 0.0, None)
            try:
                shift = phase_cross_correlation(
                    ca, cb, upsample_factor=4, normalization=None)[0]
            except Exception:                            # noqa: BLE001
                continue
            wa, wb = ca * win, cb * win
            dy, dx = -float(shift[0]), -float(shift[1])   # newer = older + d
            u = dx * GRID_KM / dt_min
            v = -dy * GRID_KM / dt_min                    # rows run south
            if math.hypot(u, v) > MAX_KMMIN:
                continue
            w = float(wa.sum() * wb.sum())
            bu[i, j], bv[i, j], bw[i, j] = u * w, v * w, w
    if not (bw > 0).any():
        return None
    # Echo-weighted smoothing over the blocks, the empty ones taking
    # their neighbours' -- and, far from any echo, the field's mean.
    su = ndimage.gaussian_filter(bu, 1.0, mode="nearest")
    sv = ndimage.gaussian_filter(bv, 1.0, mode="nearest")
    sw = ndimage.gaussian_filter(bw, 1.0, mode="nearest")
    mu, mv = bu.sum() / bw.sum(), bv.sum() / bw.sum()
    tiny = sw <= 1e-9 * bw.max()
    fu = np.where(tiny, mu, su / np.where(tiny, 1.0, sw))
    fv = np.where(tiny, mv, sv / np.where(tiny, 1.0, sw))
    # Up to the grid: block centres sit at start + BLOCK/2.
    yy, xx = np.mgrid[0:n, 0:n]
    fy = (yy - BLOCK_PX / 2.0) / STRIDE_PX
    fx = (xx - BLOCK_PX / 2.0) / STRIDE_PX
    u = ndimage.map_coordinates(fu, [fy, fx], order=1, mode="nearest")
    v = ndimage.map_coordinates(fv, [fy, fx], order=1, mode="nearest")
    return u.astype(np.float32), v.astype(np.float32)


def motion_field(grids, valids):
    """(u, v) km/min on the grid off `grids` (oldest first, with their
    `valids`): the pairs averaged, the newest pair counted twice; None
    when no pair shows motion."""
    acc_u = acc_v = None
    wsum = 0.0
    pairs = list(zip(grids[:-1], grids[1:], valids[:-1], valids[1:]))
    for k, (a, b, ta, tb) in enumerate(pairs):
        dt = (tb - ta).total_seconds() / 60.0
        if dt <= 0.5:
            continue
        got = _pair_motion(a, b, dt)
        if got is None:
            continue
        w = 2.0 if k == len(pairs) - 1 else 1.0
        if acc_u is None:
            acc_u, acc_v = got[0] * w, got[1] * w
        else:
            acc_u = acc_u + got[0] * w
            acc_v = acc_v + got[1] * w
        wsum += w
    if acc_u is None:
        return None
    return acc_u / wsum, acc_v / wsum


def advect(grid, u, v, minutes):
    """`grid` carried `minutes` on by (u, v) km/min: each cell reads the
    grid where the flow came from."""
    from scipy import ndimage
    n = grid.shape[0]
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    sx = xx - u * minutes / GRID_KM
    sy = yy + v * minutes / GRID_KM                   # rows run south
    return ndimage.map_coordinates(grid, [sy, sx], order=1, mode="constant",
                                   cval=FILL_DBZ).astype(np.float32)


def to_radial(grid, valid, lat=None, lon=None, bar="", az_deg=0.5,
              gate_km=1.0):
    """A grid as the radial dict render_ppi draws: 0.5 deg x 1 km, out to
    GRID_HALF_KM, gates under FLOOR_DBZ masked."""
    from scipy import ndimage
    naz = int(round(360.0 / az_deg))
    ng = int(GRID_HALF_KM / gate_km)
    a = np.radians((np.arange(naz) + 0.5) * az_deg)[:, None]
    r = ((np.arange(ng) + 0.5) * gate_km)[None, :]
    x = r * np.sin(a)
    y = r * np.cos(a)
    cx = (x + GRID_HALF_KM) / GRID_KM - 0.5
    cy = (GRID_HALF_KM - y) / GRID_KM - 0.5
    vals = ndimage.map_coordinates(grid, [cy, cx], order=1, mode="constant",
                                   cval=FILL_DBZ).astype(np.float32)
    data = np.ma.masked_less(vals, FLOOR_DBZ)
    return dict(kind="radial",
                az=np.arange(naz + 1, dtype=float) * az_deg,
                rng=np.arange(ng + 1, dtype=float) * gate_km,
                data=data, rf=None, el=None, valid=valid, lat=lat, lon=lon,
                vcp=None, op_mode=None, bar=bar)


def mean_motion(u, v, grid):
    """(from-bearing deg, kt) of the flow where there is echo, weighted by
    the echo, or None."""
    m = grid >= ECHO_DBZ
    if not m.any():
        return None
    w = np.clip(grid[m], 0.0, None) + 1.0
    mu, mv = float(np.sum(u[m] * w) / w.sum()), float(np.sum(v[m] * w) / w.sum())
    spd = math.hypot(mu, mv) * KT_PER_KMMIN
    toward = math.degrees(math.atan2(mu, mv)) % 360.0
    return (toward + 180.0) % 360.0, spd


def nowcast(scans, leads=LEADS_MIN):
    """`scans`: [(valid, radial dict)] of the newest reflectivity scans,
    any order. Returns ([(valid, radial)] one per lead, info) -- info:
    {scans, base, motion: (from deg, kt) or None, still: bool}. With one
    scan, or none that moves, the newest scan is carried unmoved and
    `still` says so (the bar says it too)."""
    scans = sorted(scans, key=lambda s: s[0])[-SCANS:]
    if not scans:
        return [], {"scans": 0, "base": None, "motion": None, "still": True}
    valids = [s[0] for s in scans]
    grids = [to_grid(s[1]) for s in scans]
    base = valids[-1]
    latest = grids[-1]
    uv = motion_field(grids, valids) if len(grids) >= 2 else None
    still = uv is None
    if still:
        u = v = np.zeros_like(latest)
        mm = None
    else:
        u, v = uv
        mm = mean_motion(u, v, latest)
    head = scans[-1][1]
    out = []
    for lead in leads:
        g = advect(latest, u, v, float(lead))
        if still:
            bar = (f"FrostByte nowcast +{lead} min · no motion to read off "
                   f"{len(scans)} scan{'s' if len(scans) != 1 else ''}: "
                   "the newest carried unmoved")
        else:
            said = (f"storms from {mm[0]:03.0f}° at {mm[1]:.0f} kt"
                    if mm else "flow read block by block")
            bar = (f"FrostByte nowcast +{lead} min · advection of the last "
                   f"{len(scans)} scans · {said} · no growth, no decay")
        out.append((base + timedelta(minutes=lead),
                    to_radial(g, base + timedelta(minutes=lead),
                              head.get("lat"), head.get("lon"), bar)))
    return out, {"scans": len(scans), "base": base, "motion": mm,
                 "still": still}
