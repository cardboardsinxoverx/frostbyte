#!/usr/bin/env python3
"""FrostByte NEXRAD Level II analysis: what GR2Analyst makes of the base
data, made here in numpy off nexrad_l2's sweeps.

    dealias(sweep)             velocity unfolded past the Nyquist (DV)
    storm_relative(dv, motion) the storm's own motion taken out (SRV)
    column_products(volume)    18 dBZ echo tops, VIL, VIL density, MESH and
                               POSH off every reflectivity cut of a volume
    cross_section(volume, ...) a vertical slice along a line, any moment

Like nexrad_l2 this is Qt-free and matplotlib-free; radar_nexrad draws what
it returns (DV and SRV as sweeps, the column products as sweeps on a ground-
range grid, the cross-section as its own picture).

DEALIASING. A radial velocity is only known modulo twice the Nyquist
velocity Vn; a 35 m/s inbound at Vn 27 reads +19. The unfolding is done in
two passes, both alias-proof:
  1. A reference wind per range ring, fitted to the AZIMUTHAL DERIVATIVE of
     the velocities (Xu, Nai & Gao 2011, the "alias-robust VAD"). The
     difference between two neighbouring radials, wrapped into +/-Vn, does
     not care about folding: the environment changes a fraction of a m/s
     over half a degree. Its sine fit gives the wind's u and v at that
     range, and the constant (the divergence term) comes from the circular
     mean of what is left. Each gate is moved to the Nyquist interval
     nearest that reference.
  2. Regions: gates joined by jumps well under Vn are one region (scipy's
     connected components over the gate graph). A region the reference put
     in the wrong interval (a storm's inflow, a jet's core) has a boundary
     that jumps by about 2Vn against its neighbours all along; it is moved
     by the whole number of 2Vn its boundary says, biggest regions first.
     A couplet stays a couplet: its two lobes are joined around the far
     side, so the shear line between them is inside one region and nothing
     is moved across it.
What neither pass can know is a gate-to-gate shear past Vn with no smooth
way round it; those gates keep the reference's answer.

COLUMN PRODUCTS (volume codes, no tilt). The volume's reflectivity cuts are
laid on one polar grid of ground range (0.5 km) by 1 deg azimuth, each gate
at its 4/3-earth beam height. Then per column:
  ET    the 18 dBZ echo top, kft above sea level, interpolated between the
        highest tilt at or over 18 and the one above it (Lakshmanan et al.
        2013), as the RPG's EET is.
  VIL   Greene & Clark (1972), dBZ capped at 56, kg/m2.
  VILD  VIL over the echo top above the radar, g/m3 (Amburn & Wolf 1997).
  MESH  Witt et al. (1998): the severe hail index SHI between the 0 C and
        -20 C heights, MESH = 2.54 SHI^0.5 mm, drawn in inches.
  POSH  29 ln(SHI / WT) + 50 %, WT = 57.5 H0 - 121.
The 0 C and -20 C heights and the Bunkers motion come from one model column
at the radar (fb_point_sounding: RAP, else GFS), cached for the hour.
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
import contextlib
import dataclasses
import json
import logging
import math
import os
import re
from datetime import datetime, timezone

import numpy as np

import nexrad_l2

log = logging.getLogger("nexrad_l2_analysis")

MS_PER_KT = 0.514444
RE_EFF_M = 6_371_000.0 * 4.0 / 3.0       # 4/3-earth effective radius
BEAM_HALF_DEG = 0.475                     # half the WSR-88D's 0.95 deg beam


# --------------------------------------------------------------------------
# Beam geometry, 4/3 earth.
# --------------------------------------------------------------------------
def beam_height_m(slant_m, elev_deg):
    """Beam-center height above the antenna."""
    e = np.radians(elev_deg)
    r = np.asarray(slant_m, dtype=np.float64)
    return (np.sqrt(r * r + RE_EFF_M ** 2 + 2.0 * r * RE_EFF_M * np.sin(e))
            - RE_EFF_M)


def ground_to_slant(ground_m, elev_deg):
    """(slant range, height above the antenna) of the beam at elevation
    `elev_deg` over ground distance `ground_m` from the radar."""
    e = np.radians(elev_deg)
    th = np.asarray(ground_m, dtype=np.float64) / RE_EFF_M
    c = np.cos(e + th)
    return RE_EFF_M * np.sin(th) / c, RE_EFF_M * np.cos(e) / c - RE_EFF_M


def elevation_of(ground_m, height_m):
    """The elevation angle (deg) at which the beam passes `height_m` above
    the antenna over `ground_m` of ground: the inverse of ground_to_slant."""
    th = np.asarray(ground_m, dtype=np.float64) / RE_EFF_M
    h = np.asarray(height_m, dtype=np.float64) + RE_EFF_M
    # Triangle earth-center / radar / target: the target sits at (h sin th,
    # h cos th - Re) from the radar in the plane of the beam.
    x = h * np.sin(th)
    y = h * np.cos(th) - RE_EFF_M
    return np.degrees(np.arctan2(y, x))


def _row_az(sw):
    """Center azimuth (deg) of every row of a sweep's regular grid."""
    return ((np.arange(sw.shape[0], dtype=np.float64) + 0.5)
            * float(sw.az_spacing)) % 360.0


def _row_elev(sw):
    e = np.asarray(sw.elev, dtype=np.float64)
    return np.where(np.isfinite(e), e, float(sw.elevation))


def _gate_km(sw):
    return (float(sw.first_gate_km)
            + np.arange(sw.shape[1], dtype=np.float64) * float(sw.gate_km))


def _derived(sw, moment, data, derived, unit=None, **extra):
    """A derived Sweep on `sw`'s grid holding float32 `data`. The source's
    codes ride along for its fold mask (Sweep.fold): a gate the radar
    marked range folded is still one after dealiasing."""
    return dataclasses.replace(
        sw, moment=moment, data=np.asarray(data, dtype=np.float32),
        unit=sw.unit if unit is None else unit, derived=derived, **extra)


# --------------------------------------------------------------------------
# Dealiasing.
# --------------------------------------------------------------------------
BAND_KM = 3.0          # range ring width of one reference-wind fit
MIN_FIT_GATES = 150    # a ring needs this many azimuth pairs to fit
MIN_FIT_SPREAD = 0.15  # ... spread round enough of the circle (det / n^2;
                       # 0.15 is about a 120 deg arc)
MIN_FIT_COHERENCE = 0.6  # |mean exp(i pi resid / Vn)| of a ring's residual
MAX_RING_JUMP = 6.0    # m/s off the 7-ring median: a bad fit
MAX_FIT_STEP = 2.5     # m/s radial-to-radial step a fit will use
MAX_RING_GAP_KM = 30.0  # rings bridged across a wider gap are a guess
TRIM_FIT_STEP = 2.0    # m/s: the refit drops steps the first fit misses by more
MAX_FIT_CONST = 6.0    # m/s: a ring constant past this is a storm's mean
REGION_JUMP = 0.4      # neighbours closer than this x Vn are one region
MIN_REGION = 8         # smaller regions keep the reference's answer
REGION_REF_PULL = 0.02  # a region's pull toward the reference, per gate


def _wrap(x, vn):
    return x - 2.0 * vn * np.round(x / (2.0 * vn))


def ring_winds(v, az_deg, gate_km, vn, band_km=BAND_KM):
    """The alias-robust VAD: per range ring, (u cos e, v cos e, c) -- the
    first-harmonic fit of the radial velocity, found from its azimuthal
    derivative -- NaN where a ring could not be fit or its fit failed a
    check. Returns (A, B, C per ring, the ring of every gate column)."""
    nrow, ng = v.shape
    daz = np.radians(np.diff(np.append(az_deg, az_deg[0] + 360.0)))
    vn = float(vn)
    nxt = np.roll(v, -1, axis=0)
    step = _wrap(nxt - v, vn)
    d = step / daz[:, None]
    # An environment wind moves a fraction of a m/s from one radial to the
    # next (50 m/s turns 0.9 m/s per degree); what steps further is a
    # storm's own shear, which would drag the fit, or noise.
    ok = np.isfinite(d) & (np.abs(step) < max(MAX_FIT_STEP, 0.08 * vn))
    azm = np.radians(az_deg + np.degrees(daz) / 2.0)[:, None]
    ca = np.broadcast_to(np.cos(azm), v.shape)
    sa = np.broadcast_to(np.sin(azm), v.shape)
    band = np.minimum((gate_km / band_km).astype(np.int64), 10_000)
    nb = int(band.max()) + 1
    bfull = np.broadcast_to(band[None, :], v.shape)
    dazf = np.broadcast_to(daz[:, None], v.shape)
    for _trim in range(2):
        bidx = bfull[ok]
        A, B, n, det = _ring_fit(bidx, ca[ok], sa[ok], d[ok], nb)
        # Refit without the steps the first fit does not explain.
        pred = (np.nan_to_num(A)[bfull] * ca - np.nan_to_num(B)[bfull] * sa)
        ok &= np.abs((d - pred) * dazf) < TRIM_FIT_STEP
    good = (n >= MIN_FIT_GATES) & (det > MIN_FIT_SPREAD * n * n)
    A = np.where(good, A, np.nan)
    B = np.where(good, B, np.nan)
    # The constant: the circular mean of what the harmonic leaves, which
    # folding cannot move.
    azr = np.radians(az_deg)[:, None]
    harm = A[band][None, :] * np.sin(azr) + B[band][None, :] * np.cos(azr)
    res = v - harm
    okr = np.isfinite(res)
    ph = np.exp(1j * np.pi * np.where(okr, res, 0.0) / vn) * okr
    bsum = (np.bincount(np.broadcast_to(band[None, :], v.shape)[okr],
                        weights=ph[okr].real, minlength=nb)
            + 1j * np.bincount(np.broadcast_to(band[None, :], v.shape)[okr],
                               weights=ph[okr].imag, minlength=nb))
    nres = np.bincount(np.broadcast_to(band[None, :], v.shape)[okr],
                       minlength=nb)
    with np.errstate(all="ignore"):
        coherence = np.abs(bsum) / np.maximum(nres, 1)
    # A ring the harmonic does not explain (second-trip noise, a ring cut by
    # a storm's own circulation) leaves a residual scattered round the
    # Nyquist circle rather than bunched at the constant.
    good &= coherence >= MIN_FIT_COHERENCE
    C = np.where(good, vn / np.pi * np.angle(bsum), np.nan)
    # The constant is divergence plus the fall speed's share (a few m/s even
    # at 19.5 deg); a big one means the ring's mean is a storm's, not the
    # environment's.
    good &= np.abs(np.nan_to_num(C, nan=99.0)) <= MAX_FIT_CONST
    C = np.where(good, C, np.nan)
    A, B = np.where(good, A, np.nan), np.where(good, B, np.nan)
    # The wind changes slowly with range (height): a ring far off its
    # neighbours' median is a bad fit, not a jet.
    for x in (A, B):
        med = _running_median(x, 7)
        bad = np.abs(x - med) > MAX_RING_JUMP
        A[bad], B[bad], C[bad] = np.nan, np.nan, np.nan
    return A, B, C, band


def reference_wind(v, az_deg, gate_km, vn, band_km=BAND_KM):
    """ring_winds filled across the rings that had no fit: (A, B, C over
    the gate columns, trusted) -- trusted False where a column's value was
    held past the last fitted ring or bridged a gap wider than
    MAX_RING_GAP_KM, i.e. a guess."""
    A, B, C, band = ring_winds(v, az_deg, gate_km, vn, band_km)
    fitted = np.flatnonzero(np.isfinite(A))
    trusted = np.zeros(len(A), dtype=bool)
    if len(fitted):
        i = np.arange(len(A))
        nxt = np.searchsorted(fitted, i)
        lo = fitted[np.clip(nxt - 1, 0, len(fitted) - 1)]
        hi = fitted[np.clip(nxt, 0, len(fitted) - 1)]
        inside = (i >= fitted[0]) & (i <= fitted[-1])
        trusted = inside & ((hi - lo) * band_km <= MAX_RING_GAP_KM)
        trusted[fitted] = True
    A, B, C = (_fill_rings(x) for x in (A, B, C))
    return A[band], B[band], C[band], trusted[band]


def _ring_fit(bidx, c_, s_, d_, nb):
    """Least squares per ring of d = A cos(az) - B sin(az): (A, B, samples,
    determinant of the normal equations)."""
    def tot(w):
        return np.bincount(bidx, weights=w, minlength=nb)
    n = np.bincount(bidx, minlength=nb).astype(np.float64)
    scc, sss, scs = tot(c_ * c_), tot(s_ * s_), tot(c_ * s_)
    sdc, sds = tot(d_ * c_), tot(d_ * s_)
    det = scc * sss - scs * scs
    with np.errstate(all="ignore"):
        A = (sdc * sss - sds * scs) / det
        B = -(sds * scc - sdc * scs) / det
    return A, B, n, det


def _running_median(x, w):
    h = w // 2
    pad = np.pad(x, h, mode="edge")
    stack = np.vstack([pad[i:i + len(x)] for i in range(w)])
    with warnings_off():
        return np.nanmedian(stack, axis=0)


def _fill_rings(x):
    """Rings with no fit take their nearest fitted neighbours' value
    (linear between two, held past the ends); a 3-ring running median
    first knocks down a lone bad fit."""
    x = np.asarray(x, dtype=np.float64)
    ok = np.isfinite(x)
    if not ok.any():
        return x
    if ok.sum() >= 3:
        pad = np.pad(x, 1, mode="edge")
        stack = np.vstack([pad[:-2], pad[1:-1], pad[2:]])
        with np.errstate(all="ignore"), warnings_off():
            med = np.nanmedian(stack, axis=0)
        x = np.where(ok, med, np.nan)
        ok = np.isfinite(x)
    i = np.arange(len(x))
    return np.interp(i, i[ok], x[ok])


@contextlib.contextmanager
def warnings_off():
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        yield


def unfold_to(v, ref, vn):
    """Each gate of `v` moved by whole 2Vn to lie nearest `ref`."""
    return v + 2.0 * vn * np.round((ref - v) / (2.0 * vn))


def _regions(v, vn):
    """Label regions of gates joined by jumps under REGION_JUMP x Vn, the
    azimuth wrapping round. Returns (labels int32, -1 where v is NaN;
    region count)."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.csgraph import connected_components
    nrow, ng = v.shape
    ok = np.isfinite(v)
    ids = np.arange(nrow * ng, dtype=np.int32).reshape(nrow, ng)
    lim = REGION_JUMP * vn
    # azimuth neighbours (wrapping) and range neighbours
    va, vb = v, np.roll(v, -1, axis=0)
    e1 = ok & np.roll(ok, -1, axis=0) & (np.abs(vb - va) < lim)
    e2 = ok[:, :-1] & ok[:, 1:] & (np.abs(v[:, 1:] - v[:, :-1]) < lim)
    src = np.concatenate([ids[e1], ids[:, :-1][e2]])
    dst = np.concatenate([np.roll(ids, -1, axis=0)[e1], ids[:, 1:][e2]])
    n = nrow * ng
    g = coo_matrix((np.ones(len(src), dtype=np.int8), (src, dst)),
                   shape=(n, n))
    ncomp, lab = connected_components(g, directed=False)
    lab = lab.astype(np.int32).reshape(nrow, ng)
    lab[~ok] = -1
    return lab, ncomp


def _boundaries(v, lab):
    """Every neighbouring gate pair in two different regions: (region a,
    region b, v_a - v_b), both ways round."""
    pa, pb, dv = [], [], []
    for a_v, b_v, a_l, b_l in (
            (v, np.roll(v, -1, axis=0), lab, np.roll(lab, -1, axis=0)),
            (v[:, :-1], v[:, 1:], lab[:, :-1], lab[:, 1:])):
        m = (a_l >= 0) & (b_l >= 0) & (a_l != b_l)
        pa.append(a_l[m])
        pb.append(b_l[m])
        dv.append((a_v - b_v)[m])
    pa, pb, dv = (np.concatenate(x) for x in (pa, pb, dv))
    return (np.concatenate([pa, pb]), np.concatenate([pb, pa]),
            np.concatenate([dv, -dv]))


def _unfold_regions(v, vn, ref, max_rounds=3):
    """Pass 2: move whole regions by 2Vn to agree with their neighbours.
    `v` is already reference-unfolded; returns a copy.

    Regions are placed from the biggest outward, each through the region
    already placed that it shares the longest boundary with. A region's
    shift is the whole number k of 2Vn that best agrees with EVERY placed
    neighbour (boundary length x the jump left across it) plus a light pull
    toward the environment's reference (REGION_REF_PULL x the region's size
    x how far its mean sits from the reference). A shear line a real storm
    draws is one boundary among several and cannot drag a big region off
    the environment by itself; a folded patch is surrounded by its jump."""
    import heapq
    v = v.copy()
    for _round in range(max_rounds):
        lab, ncomp = _regions(v, vn)
        if ncomp <= 1:
            break
        sel = lab >= 0
        size = np.bincount(lab[sel], minlength=ncomp)
        dref = np.bincount(lab[sel], weights=(v - ref)[sel],
                           minlength=ncomp) / np.maximum(size, 1)
        a, b, dv = _boundaries(v, lab)
        if not len(a):
            break
        key = a.astype(np.int64) * ncomp + b
        uk, inv = np.unique(key, return_inverse=True)
        cnt = np.bincount(inv)
        mean = np.bincount(inv, weights=dv) / cnt
        ra, rb = uk // ncomp, uk % ncomp
        big = size >= MIN_REGION
        keep = big[ra] & big[rb]
        # nbrs[r] = [(boundary length, neighbour, mean(v_nbr - v_r))]
        nbrs = {}
        for x, y, c, m in zip(ra[keep].tolist(), rb[keep].tolist(),
                              cnt[keep].tolist(), mean[keep].tolist()):
            nbrs.setdefault(y, []).append((c, x, m))
        shift = np.zeros(ncomp, dtype=np.int64)
        placed = np.zeros(ncomp, dtype=bool)
        ks = np.arange(-3, 4)
        moved = False

        def place(r):
            cost = REGION_REF_PULL * size[r] * np.abs(dref[r] + 2 * vn * ks)
            for c, o, m in nbrs.get(r, ()):
                if placed[o]:
                    cost = cost + c * np.abs(m + 2 * vn * (shift[o] - ks))
            return int(ks[int(np.argmin(cost))])

        for root in np.argsort(-size):
            root = int(root)
            if placed[root] or size[root] < MIN_REGION:
                continue
            shift[root] = place(root)
            placed[root] = True
            moved |= shift[root] != 0
            heap = [(-c, o) for c, o, _m in nbrs.get(root, ())]
            heapq.heapify(heap)
            while heap:
                _negc, r = heapq.heappop(heap)
                if placed[r]:
                    continue
                shift[r] = place(r)
                placed[r] = True
                moved |= shift[r] != 0
                for c, o, _m in nbrs.get(r, ()):
                    if not placed[o]:
                        heapq.heappush(heap, (-c, o))
        if not moved:
            break
        v[sel] += 2.0 * vn * shift[lab[sel]]
    return v


def _components(ok):
    """Connected areas of data (4-neighbour, the azimuth wrapping round):
    (labels int32, -1 off data; count)."""
    from scipy import ndimage
    lab, n = ndimage.label(ok)
    lab = lab.astype(np.int32) - 1
    if n > 1:
        # Join the areas the 0/360 seam splits: union by the first row's
        # label meeting the last row's.
        a, b = lab[0], lab[-1]
        m = (a >= 0) & (b >= 0) & (a != b)
        if m.any():
            parent = np.arange(n)

            def find(x):
                while parent[x] != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x
            for x, y in zip(a[m].tolist(), b[m].tolist()):
                rx, ry = find(x), find(y)
                if rx != ry:
                    parent[max(rx, ry)] = min(rx, ry)
            root = np.array([find(i) for i in range(n)])
            _u, root = np.unique(root, return_inverse=True)
            lab = np.where(lab >= 0, root[np.maximum(lab, 0)], -1).astype(np.int32)
            n = int(root.max()) + 1
    return lab, n


def unwrap(v, vn, ref):
    """Velocity as phase, unwrapped in two dimensions (quality-guided, the
    azimuth wrapping round), then each connected echo area moved by the
    whole 2Vn that sits it best on the reference."""
    from skimage.restoration import unwrap_phase
    ok = np.isfinite(v)
    if not ok.any():
        return v.copy()
    ph = np.ma.masked_array(np.where(ok, v, 0.0) * (np.pi / vn), mask=~ok)
    with warnings_off():
        uw = unwrap_phase(ph, wrap_around=(True, False))
    vu = np.asarray(np.ma.filled(uw, np.nan), dtype=np.float64) * (vn / np.pi)
    # What the unwrap added is whole 2Vn: keep the raw value plus exactly
    # that, so no rounding creeps into the picture.
    vu = v + 2.0 * vn * np.round((vu - v) / (2.0 * vn))
    lab, n = _components(ok)
    sel = lab >= 0
    off = (ref - vu)[sel] / (2.0 * vn)
    size = np.bincount(lab[sel], minlength=n)
    # Per area: the median fold offset against the reference.
    order = np.lexsort((off, lab[sel]))
    ls, os_ = lab[sel][order], off[order]
    start = np.searchsorted(ls, np.arange(n))
    med = os_[np.minimum(start + size // 2, len(os_) - 1)]
    k = np.round(med)
    vu[sel] += 2.0 * vn * k[lab[sel]]
    # A speck too small to trust its own unwrap takes the reference's fold.
    tiny = sel & (size[np.maximum(lab, 0)] < MIN_REGION)
    vu[tiny] = unfold_to(v[tiny], ref[tiny], vn)
    return vu


def dealias(sw, profile=None):
    """A VEL Sweep unfolded (DV), in m/s like the input. `profile` (a
    WindProfile, e.g. vad_profile's) gives the reference wherever the
    sweep's own rings could not be fit -- the far echoes of a mid tilt,
    kilometres above anything the sweep fit."""
    v = sw.values().astype(np.float64)
    vn = float(sw.nyquist_ms)
    if not np.isfinite(vn) or vn <= 0:
        return _derived(sw, "DV", v, "not dealiased (no Nyquist)")
    az = _row_az(sw)
    rng = _gate_km(sw)
    A, B, C, trusted = reference_wind(v, az, rng, vn)
    azr = np.radians(az)[:, None]
    ref = C[None, :] + A[None, :] * np.sin(azr) + B[None, :] * np.cos(azr)
    how = "dealiased"
    if profile is not None and not trusted.all():
        prof = profile.radial(az, rng, sw.elevation, sw.alt_m)
        if prof is not None:
            ref = np.where(trusted[None, :] | ~np.isfinite(prof), ref, prof)
    if not np.isfinite(ref).any():
        how = "dealiased (no VAD reference)"
    ref = np.where(np.isfinite(ref), ref, 0.0)
    out = _unfold_regions(unwrap(v, vn, ref), vn, ref)
    return _derived(sw, "DV", out.astype(np.float32), how)


@dataclasses.dataclass
class WindProfile:
    """u, v (m/s) by height above sea level (m), every PROFILE_DZ_M."""
    z_m: np.ndarray
    u: np.ndarray
    v: np.ndarray
    source: str = "VAD"

    def at(self, h_m):
        ok = np.isfinite(self.u) & np.isfinite(self.v)
        if not ok.any():
            return None, None
        z = self.z_m[ok]
        return (np.interp(h_m, z, self.u[ok]), np.interp(h_m, z, self.v[ok]))

    def radial(self, az_deg, gate_km, elev_deg, alt_m):
        """The profile's radial velocity on a sweep's grid, [rows, gates]."""
        alt = float(alt_m) if np.isfinite(alt_m) else 0.0
        h = beam_height_m(np.asarray(gate_km) * 1000.0, elev_deg) + alt
        u, v = self.at(h)
        if u is None:
            return None
        ce = math.cos(math.radians(elev_deg))
        azr = np.radians(az_deg)[:, None]
        return (u[None, :] * np.sin(azr) + v[None, :] * np.cos(azr)) * ce


PROFILE_DZ_M = 250.0
PROFILE_TOP_M = 20_000.0
VAD_EPOCH = 2
PROFILE_MAX_JUMP = 8.0    # m/s off the 9-level (2 km) median


def cut_rings(sw):
    """One velocity cut's fitted rings as [(height MSL m, u, v)] (m/s)."""
    v = sw.values().astype(np.float64)
    vn = float(sw.nyquist_ms)
    if not np.isfinite(vn) or vn <= 0:
        return []
    rng = _gate_km(sw)
    A, B, _C, band = ring_winds(v, _row_az(sw), rng, vn)
    e = sw.elevation
    ce = math.cos(math.radians(e))
    alt = float(sw.alt_m) if np.isfinite(sw.alt_m) else 0.0
    out = []
    for i in np.flatnonzero(np.isfinite(A)):
        r_km = (i + 0.5) * BAND_KM
        h = float(beam_height_m(r_km * 1000.0, e)) + alt
        out.append((round(h, 1), round(float(A[i]) / ce, 2),
                    round(float(B[i]) / ce, 2)))
    return out


def vad_profile(volume, upto_el=None, idx=None):
    """The volume's own wind profile off the velocity cuts ALREADY in its
    cache file (never a fetch), up to cut `upto_el`: each cut's rings are
    fit once and kept beside the volume (<name>.vad.json), and the profile
    is their median per PROFILE_DZ_M of height. None with no rings."""
    idx = idx or volume.index()
    path = volume.path + ".vad.json"
    kept = {}
    with contextlib.suppress(OSError, ValueError):
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
        if got.get("v") == VAD_EPOCH:
            kept = got.get("cuts", {})
    changed = False
    for el, _a in moment_cuts(idx, "VEL"):
        if upto_el is not None and el > upto_el:
            continue
        c = idx["cuts"].get(str(el))
        if not c or not (c["end"] or idx.get("complete")):
            continue
        if str(el) in kept:
            continue
        sw = volume.read_cut(el, "VEL", idx)
        kept[str(el)] = cut_rings(sw) if sw is not None else []
        changed = True
    if changed and volume.ref is not None:
        tmp = path + f".{os.getpid()}.tmp"
        with contextlib.suppress(OSError):
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"v": VAD_EPOCH, "cuts": kept}, f)
            os.replace(tmp, path)
    rows = [r for el, rs in kept.items()
            if upto_el is None or int(el) <= upto_el for r in rs]
    if not rows:
        return None
    h, u, v = (np.array(x, dtype=np.float64) for x in zip(*rows))
    z = np.arange(0.0, PROFILE_TOP_M + 1, PROFILE_DZ_M)
    k = np.clip(np.round(h / PROFILE_DZ_M).astype(np.int64), 0, len(z) - 1)
    U = np.full(len(z), np.nan)
    V = np.full(len(z), np.nan)
    for b in np.unique(k):
        m = k == b
        U[b] = np.median(u[m])
        V[b] = np.median(v[m])
    # A height whose wind is far off the heights around it is a bad ring,
    # not a jet.
    for x in (U, V):
        bad = np.abs(x - _running_median(x, 9)) > PROFILE_MAX_JUMP
        U[bad], V[bad] = np.nan, np.nan
    if not np.isfinite(U).any():
        return None
    return WindProfile(z, U, V, "VAD")


# --------------------------------------------------------------------------
# Storm motion and storm-relative velocity.
# --------------------------------------------------------------------------
@dataclasses.dataclass
class Motion:
    """A storm motion: the direction it comes FROM (deg) and its speed (kt),
    as NST and the SPC write it, and where it came from."""
    dir_from: float
    kt: float
    source: str = "user"

    @property
    def uv_ms(self):
        s = self.kt * MS_PER_KT
        r = math.radians(self.dir_from)
        return -s * math.sin(r), -s * math.cos(r)

    def text(self):
        return f"{self.dir_from:03.0f}/{self.kt:.0f} kt"


_MOTION_RE = re.compile(r"^\s*(\d{1,3}(?:\.\d+)?)\s*[/@ ]\s*(\d{1,3}(?:\.\d+)?)\s*(?:kts?|kt)?\s*$",
                        re.I)


def parse_motion(text):
    """'240/35' (from 240 deg at 35 kt) -> Motion, or None."""
    m = _MOTION_RE.match(str(text or ""))
    if not m:
        return None
    d, s = float(m.group(1)), float(m.group(2))
    if not (0 <= d <= 360 and 0 <= s <= 150):
        return None
    return Motion(d % 360.0, s, "user")


def storm_relative(dv, motion):
    """SRV: a dealiased sweep less the storm motion's radial component."""
    u, v = motion.uv_ms
    az = np.radians(_row_az(dv))[:, None]
    ce = np.cos(np.radians(_row_elev(dv)))[:, None]
    srv = dv.values() - ((u * np.sin(az) + v * np.cos(az)) * ce).astype(np.float32)
    return _derived(dv, "SRV", srv, f"storm motion {motion.text()} "
                    f"({motion.source})")


# --------------------------------------------------------------------------
# The environment at the radar: one model column per site per hour.
# --------------------------------------------------------------------------
def _env_dir():
    d = os.path.join(nexrad_l2.cache_root(), "_env")
    os.makedirs(d, exist_ok=True)
    return d


def environment_from_profile(p_hpa, z_m, t_c, u_ms, v_ms):
    """{bunkers_rm, h0_m, hm20_m} (MSL heights; motion as (dir_from, kt))
    from a column, surface first. Missing pieces are None."""
    out = {"bunkers_rm": None, "h0_m": None, "hm20_m": None}
    p = np.asarray(p_hpa, float)
    z = np.asarray(z_m, float)
    t = np.asarray(t_c, float)
    u = np.asarray(u_ms, float)
    v = np.asarray(v_ms, float)
    o = np.argsort(-p)
    p, z, t, u, v = p[o], z[o], t[o], u[o], v[o]
    for key, lvl in (("h0_m", 0.0), ("hm20_m", -20.0)):
        out[key] = _first_crossing(z, t, lvl)
    try:
        from metpy.calc import bunkers_storm_motion
        from metpy.units import units
        rm, _lm, _mean = bunkers_storm_motion(
            p * units.hPa, u * units("m/s"), v * units("m/s"),
            (z - z[0]) * units.m)
        ur, vr = float(rm[0].m_as("m/s")), float(rm[1].m_as("m/s"))
        spd = math.hypot(ur, vr) / MS_PER_KT
        dfrom = (math.degrees(math.atan2(-ur, -vr))) % 360.0
        out["bunkers_rm"] = (round(dfrom, 1), round(spd, 1))
    except Exception as e:                               # noqa: BLE001
        log.info("Bunkers motion not computed (%s)", e)
    return out


def _first_crossing(z, t, lvl):
    """The lowest height where t falls through `lvl` going up."""
    if not len(t) or t[0] <= lvl:
        return float(z[0]) if len(t) and t[0] <= lvl else None
    for i in range(1, len(t)):
        if t[i] <= lvl < t[i - 1]:
            f = (t[i - 1] - lvl) / (t[i - 1] - t[i])
            return float(z[i - 1] + f * (z[i] - z[i - 1]))
    return None


def environment(icao, lat, lon, when, fetch=True):
    """The column at the radar for the hour of `when`, cached on disk:
    {bunkers_rm, h0_m, hm20_m, model, valid} or None when no model answers
    (a volume older than the THREDDS model archive, or no network)."""
    hour = when.astimezone(timezone.utc).strftime("%Y%m%d%H")
    path = os.path.join(_env_dir(), f"{icao.upper()}_{hour}.json")
    with contextlib.suppress(OSError, ValueError):
        with open(path, encoding="utf-8") as f:
            got = json.load(f)
        return got or None
    if not fetch:
        return None
    try:
        import fb_point_sounding as ps
        df, valid, model = ps.point_profile(lat, lon, when=when)
        env = environment_from_profile(
            df["pressure"], df["height"], df["temperature"], df["u"],
            df["v"])
        env.update(model=model, valid=valid.isoformat())
    except Exception as e:                               # noqa: BLE001
        log.warning("no model column at %s for %s (%s)", icao, hour, e)
        env = {}
    # A miss is remembered too (for the hour): a historical volume's hour
    # never comes back, and asking again would cost every frame a timeout.
    tmp = path + f".{os.getpid()}.tmp"
    with contextlib.suppress(OSError):
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(env, f)
        os.replace(tmp, path)
    return env or None


def resolve_motion(spec, icao=None, lat=None, lon=None, when=None):
    """A Motion from a spec: '240/35', or 'bunkers' (the default) for the
    Bunkers right mover off the model column at the radar. None when
    neither answers."""
    m = parse_motion(spec)
    if m is not None:
        return m
    if icao and when is not None and lat is not None:
        env = environment(icao, lat, lon, when)
        if env and env.get("bunkers_rm"):
            d, s = env["bunkers_rm"]
            return Motion(float(d), float(s),
                          f"Bunkers RM, {str(env.get('model', '')).upper()}")
    return None


# --------------------------------------------------------------------------
# Column products off a whole volume.
# --------------------------------------------------------------------------
COLUMN_KM = 0.5              # ground-range bin
COLUMN_MAX_KM = 300.0
COLUMN_AZ = 1.0              # azimuth bin, deg
ET_DBZ = 18.0
VIL_CAP_DBZ = 56.0
VIL_FLOOR = 1.0             # kg/m2
NO_ECHO_DBZ = -40.0         # an in-range gate with nothing in it
ET_QUIET_DBZ = 0.0          # what a quiet tilt above an echo top counts as
COLUMN_EPOCH = 3             # bump when a column product's math changes


def ref_cuts(idx):
    """One cut per distinct elevation that carries reflectivity: the
    surveillance cut where the VCP splits one, the first of SAILS repeats.
    [(el_num, angle)], lowest first."""
    plan = idx.get("plan")
    if plan:
        cands = [(i + 1, float(a), k) for i, (a, k) in enumerate(plan)]
    else:
        cands = [(int(e), float(c["a"]), nexrad_l2._kind_of(c.get("m")))
                 for e, c in idx.get("cuts", {}).items()]
    best = {}
    for el, a, k in cands:
        seen = idx.get("cuts", {}).get(str(el))
        if seen and "REF" not in (seen.get("m") or ()):
            continue
        key = round(a, 1)
        rank = {"S": 0, "B": 1, "D": 2}.get(k, 3)
        if key not in best or (rank, el) < best[key][0]:
            best[key] = ((rank, el), el, a)
    return sorted(((el, a) for _r, el, a in best.values()), key=lambda x: x[1])


def column_grid(volume, max_km=COLUMN_MAX_KM):
    """The volume's reflectivity on one ground-range polar grid.

    Returns (Z [ntilt, naz, ns] float32 dBZ NaN, H [ntilt, ns] float32 beam
    heights above sea level in m, ground edges km, meta Sweep of the lowest
    cut) or None when the volume has no reflectivity."""
    idx = volume.index()
    cuts = ref_cuts(idx)
    if not cuts:
        return None
    naz = int(round(360.0 / COLUMN_AZ))
    ns = int(round(max_km / COLUMN_KM))
    ground_m = (np.arange(ns) + 0.5) * COLUMN_KM * 1000.0
    Z = np.full((len(cuts), naz, ns), np.nan, dtype=np.float32)
    H = np.full((len(cuts), ns), np.nan, dtype=np.float32)
    meta = None
    k = 0
    for el, _a in cuts:
        sw = volume.read_cut(el, "REF", idx)
        if sw is None:
            continue
        if meta is None:
            meta = sw
        val = sw.values()
        e = sw.elevation
        slant, hgt = ground_to_slant(ground_m, e)
        j = np.round((slant / 1000.0 - sw.first_gate_km) / sw.gate_km)
        inside = (j >= 0) & (j < val.shape[1])
        j = np.clip(j, 0, val.shape[1] - 1).astype(np.int64)
        # Rows onto 1 deg: the max of the rows in each bin (a super-res cut
        # has two), so a core is never thinned away.
        per = max(1, int(round(COLUMN_AZ / sw.az_spacing)))
        rows = val.shape[0] // per * per
        with warnings_off():
            v = np.nanmax(val[:rows].reshape(-1, per, val.shape[1]), axis=1)
        if v.shape[0] != naz:
            src = (np.arange(naz) * v.shape[0]) // naz
            v = v[src]
        # In range and quiet is an answer (no echo), out of range is none:
        # an echo top interpolates toward the first, never the second.
        g = np.where(np.isnan(v[:, j]), NO_ECHO_DBZ, v[:, j])
        g[:, ~inside] = np.nan
        Z[k] = g
        H[k] = (hgt + (sw.alt_m if np.isfinite(sw.alt_m) else 0.0)).astype(np.float32)
        k += 1
        del val, v, g, sw
    if meta is None:
        return None
    edges = np.arange(ns + 1) * COLUMN_KM
    return Z[:k], H[:k], edges, meta


def echo_top_m(Z, H, thr=ET_DBZ):
    """Highest height (MSL m) where the column reaches `thr` dBZ, NaN where
    it never does. Interpolated linearly in dBZ toward the tilt above
    (Lakshmanan et al. 2013), a tilt with no echo there counting as
    ET_QUIET_DBZ; the beam center of the volume's top tilt when the column
    is still over `thr` there."""
    nt = Z.shape[0]
    at = np.nan_to_num(Z, nan=-99.0) >= thr
    anyv = at.any(axis=0)
    # index of the highest tilt at or over thr
    top = nt - 1 - np.argmax(at[::-1], axis=0)
    Hb = np.broadcast_to(H[:, None, :], Z.shape)
    ii = np.clip(top, 0, nt - 1)
    h_top = np.take_along_axis(Hb, ii[None], 0)[0]
    z_top = np.take_along_axis(Z, ii[None], 0)[0]
    up = np.clip(top + 1, 0, nt - 1)
    h_up = np.take_along_axis(Hb, up[None], 0)[0]
    z_up = np.take_along_axis(Z, up[None], 0)[0]
    has_up = (top + 1 < nt) & np.isfinite(z_up) & (z_up < thr)
    # A tilt above with no echo at all is read as a weak one, not as none.
    z_up = np.maximum(z_up, ET_QUIET_DBZ)
    with np.errstate(all="ignore"):
        f = (z_top - thr) / (z_top - z_up)
        interp = h_top + np.clip(f, 0.0, 1.0) * (h_up - h_top)
    out = np.where(has_up, interp, h_top)
    return np.where(anyv, out, np.nan).astype(np.float32)


def vil_kgm2(Z, H):
    """Vertically integrated liquid, kg/m2 (Greene & Clark 1972)."""
    z = 10.0 ** (np.minimum(np.nan_to_num(Z, nan=-99.0), VIL_CAP_DBZ) / 10.0)
    z[np.nan_to_num(Z, nan=-99.0) < 0] = 0.0
    zm = 0.5 * (z[1:] + z[:-1])
    dh = np.diff(H, axis=0)[:, None, :]
    dh = np.where(np.isfinite(dh) & (dh > 0), dh, 0.0)
    vil = (3.44e-6 * zm ** (4.0 / 7.0) * dh).sum(axis=0)
    valid = np.isfinite(Z).any(axis=0)
    # Under a kg/m2 is clear air and light rain: the RPG's DVL does not
    # paint it either.
    return np.where(valid & (vil >= VIL_FLOOR), vil, np.nan).astype(np.float32)


def shi(Z, H, h0_m, hm20_m):
    """Witt's severe hail index SHI (J/m/s): hail kinetic energy flux over
    the 0 C level, weighted up to -20 C."""
    Zf = np.nan_to_num(Z, nan=-99.0).astype(np.float64)
    wz = np.clip((Zf - 40.0) / 10.0, 0.0, 1.0)
    e = 5e-6 * 10.0 ** (0.084 * Zf) * wz
    Hb = np.broadcast_to(H[:, None, :].astype(np.float64), Z.shape)
    span = max(1.0, float(hm20_m) - float(h0_m))
    wt = np.clip((Hb - float(h0_m)) / span, 0.0, 1.0)
    f = wt * e
    f[~np.isfinite(Hb)] = 0.0
    dh = np.diff(np.where(np.isfinite(Hb), Hb, 0.0), axis=0)
    above = (Hb[1:] > h0_m) & (dh > 0)
    val = 0.5 * (f[1:] + f[:-1]) * np.where(above, dh, 0.0)
    return (0.1 * val.sum(axis=0)).astype(np.float32)


def mesh_mm(shi_):
    return (2.54 * np.sqrt(np.maximum(shi_, 0.0))).astype(np.float32)


def posh_pct(shi_, h0_arl_m):
    wt = max(20.0, 57.5 * (float(h0_arl_m) / 1000.0) - 121.0)
    with np.errstate(all="ignore"):
        p = 29.0 * np.log(shi_ / wt) + 50.0
    p = np.where(shi_ > 0, p, 0.0)
    return np.clip(np.round(p / 10.0) * 10.0, 0.0, 100.0).astype(np.float32)


COLUMN_UNITS = {"ET": "kft", "VIL": "kg/m²", "VILD": "g/m³", "MESH": "in",
                "POSH": "%"}


def column_products(volume, env=None):
    """{ET, VIL, VILD, MESH, POSH} float32 [naz, ns] (in COLUMN_UNITS, NaN
    none) plus 'meta' (the lowest REF Sweep), 'edges_km' and 'why' notes.
    MESH and POSH need the environment's 0/-20 C heights; without them they
    are absent and 'why' says so. Cached beside the volume file."""
    env = env or {}
    h0, h20 = env.get("h0_m"), env.get("hm20_m")
    cache = f"{volume.path}.col{COLUMN_EPOCH}"
    if h0 is not None and h20 is not None:
        cache += f"_{int(round(h0))}_{int(round(h20))}"
    cache += ".npz"
    got = _load_columns(cache)
    grid = None
    if got is None:
        grid = column_grid(volume)
        if grid is None:
            return None
        Z, H, edges, meta = grid
        alt = float(meta.alt_m) if np.isfinite(meta.alt_m) else 0.0
        et = echo_top_m(Z, H)
        vil = vil_kgm2(Z, H)
        with np.errstate(all="ignore"):
            vild = np.where(vil >= 1.0,
                            vil / np.maximum(et - alt, 1000.0) * 1000.0,
                            np.nan).astype(np.float32)
        out = {"ET": np.where(np.isfinite(et), et / 0.3048 / 1000.0, np.nan)
               .astype(np.float32),
               "VIL": vil, "VILD": vild}
        if h0 is not None and h20 is not None:
            s = shi(Z, H, h0, h20)
            mm = mesh_mm(s)
            out["MESH"] = np.where(mm >= 2.54, mm / 25.4, np.nan).astype(np.float32)
            out["POSH"] = np.where(s > 0, posh_pct(s, float(h0) - alt),
                                   np.nan).astype(np.float32)
            out["POSH"][out["POSH"] <= 0] = np.nan
        _save_columns(cache, out, edges, meta, Z.shape[0])
        got = _load_columns(cache)
        if got is None:                 # unwritable cache: use what we have
            got = dict(out, edges_km=edges, ntilt=Z.shape[0])
        del Z, H
    meta = grid[3] if grid is not None else None
    if meta is None:
        idx = volume.index()
        cuts = ref_cuts(idx)
        meta = volume.read_cut(cuts[0][0], "REF", idx) if cuts else None
        if meta is None:
            return None
    got["meta"] = meta
    got["why"] = ("" if "MESH" in got else
                  "MESH and POSH need the 0 °C and −20 °C heights, and no "
                  "model column at the radar answered for this hour")
    return got


def _save_columns(path, out, edges, meta, ntilt):
    tmp = path + f".{os.getpid()}.tmp.npz"
    try:
        np.savez_compressed(tmp, edges_km=edges, ntilt=ntilt,
                            **{k: v.astype(np.float16) for k, v in out.items()})
        os.replace(tmp, path)
    except OSError as e:
        log.warning("column products not cached (%s)", e)
        with contextlib.suppress(OSError):
            os.remove(tmp)


def _load_columns(path):
    try:
        with np.load(path) as f:
            got = {k: f[k].astype(np.float32) for k in f.files
                   if k not in ("edges_km", "ntilt")}
            got["edges_km"] = f["edges_km"]
            got["ntilt"] = int(f["ntilt"])
            return got
    except (OSError, ValueError, KeyError):
        return None


def column_sweep(cols, product):
    """One column product as a derived Sweep on its ground-range grid, so
    radar_nexrad draws it as it draws a PPI (a ground range IS where the
    column sits)."""
    meta = cols["meta"]
    data = cols.get(product)
    if data is None:
        return None
    naz = data.shape[0]
    spacing = 360.0 / naz
    az = ((np.arange(naz) + 0.5) * spacing).astype(np.float32)
    what = {"ET": f"{ET_DBZ:g} dBZ top", "VIL": "VIL", "VILD": "VIL / top",
            "MESH": "Witt SHI", "POSH": "Witt SHI"}[product]
    return dataclasses.replace(
        meta, moment=product, el_num=0, tilt=0.0, az_spacing=spacing,
        first_gate_km=COLUMN_KM / 2.0, gate_km=COLUMN_KM, az=az,
        elev=np.full(naz, np.nan, dtype=np.float32),
        dt_s=np.zeros(naz, dtype=np.float32), codes=None, data=data,
        unit=COLUMN_UNITS[product],
        derived=f"{what} over {int(cols.get('ntilt', 0))} tilts")


# --------------------------------------------------------------------------
# The products as the pane asks for them.
# --------------------------------------------------------------------------
def product_sweep(volume, name, tilt=None, motion=None, env=None,
                  when=None, el=None):
    """The Sweep for any analysis product: DV or SRV at `tilt` (or off cut
    `el`, a SAILS pass of it), a column product off the whole volume.
    (None, why) when there is nothing to draw, else (sweep, "")."""
    if name in ("DV", "SRV"):
        if el is None:
            el, idx = volume.ensure_cut("VEL", tilt)
        else:
            idx = volume.index()
        sw = volume.read_cut(el, "VEL", idx) if el is not None else None
        if sw is None:
            return None, ""
        dv = dealias(sw, vad_profile(volume, upto_el=el, idx=idx))
        if name == "DV":
            return dv, ""
        m = motion
        if not isinstance(m, Motion):
            m = resolve_motion(m or "bunkers", sw.icao or volume_icao(volume),
                               sw.lat, sw.lon, when or sw.t0)
        if m is None:
            return None, ("no storm motion: the model column at the radar "
                          "did not answer, so there is no Bunkers motion — "
                          "set one by hand (Storm motion…)")
        return storm_relative(dv, m), ""
    if name in nexrad_l2.VOLUME_PRODUCTS:
        idx = volume.fetch()
        if not idx.get("complete"):
            return None, ""
        if env is None and name in ("MESH", "POSH"):
            first = ref_cuts(idx)
            meta = volume.read_cut(first[0][0], "REF", idx) if first else None
            if meta is not None:
                env = environment(meta.icao or volume_icao(volume), meta.lat,
                                  meta.lon, when or meta.t0)
        cols = column_products(volume, env)
        if cols is None:
            return None, ""
        sw = column_sweep(cols, name)
        if sw is None:
            return None, cols.get("why", "")
        return sw, ""
    raise KeyError(name)


def volume_icao(volume):
    if volume.ref is not None:
        return volume.ref.icao
    return os.path.basename(volume.path)[:4].upper()


# --------------------------------------------------------------------------
# Vertical cross-section.
# --------------------------------------------------------------------------
XSECT_TOP_M = 18_000.0
XSECT_DZ_M = 100.0
XSECT_POINTS = 400
XSECT_MAX_GAP = 4.0          # deg: tilts further apart are not bridged

# Which cuts show which moment in a slice (every distinct angle once).
_XSECT_SOURCE = {"DV": "VEL", "SRV": "VEL"}


def moment_cuts(idx, moment):
    """[(el_num, angle)] one per distinct elevation that carries `moment`
    (DV/SRV read VEL), best kind of cut first, lowest angle first."""
    base = _XSECT_SOURCE.get(moment, moment)
    prefs = nexrad_l2._CARRIES.get(base, ("S", "B", "D"))
    need = "PHI" if base == "KDP" else base
    plan = idx.get("plan")
    if plan:
        cands = [(i + 1, float(a), k) for i, (a, k) in enumerate(plan)]
    else:
        cands = [(int(e), float(c["a"]), nexrad_l2._kind_of(c.get("m")))
                 for e, c in idx.get("cuts", {}).items()]
    best = {}
    for el, a, k in cands:
        seen = idx.get("cuts", {}).get(str(el))
        if seen and need not in (seen.get("m") or ()):
            continue
        if not seen and k not in prefs:
            continue
        rank = prefs.index(k) if k in prefs else len(prefs)
        key = round(a, 1)
        if key not in best or (rank, el) < best[key][0]:
            best[key] = ((rank, el), el, a)
    return sorted(((el, a) for _r, el, a in best.values()), key=lambda x: x[1])


def _xy_of(lat, lon, lat0, lon0):
    """Ground (x east, y north) m of a point from the radar, azimuthal
    equidistant -- the PPI's own plane."""
    from pyproj import Proj
    p = Proj(proj="aeqd", lat_0=lat0, lon_0=lon0, datum="WGS84")
    x, y = p(lon, lat)
    return float(x), float(y)


def cross_section(volume, moment, a, b, motion=None, n=XSECT_POINTS,
                  top_m=XSECT_TOP_M, dz_m=XSECT_DZ_M, fill=True):
    """A vertical slice of `moment` from point a to point b, each (lat, lon).

    Every cut that carries the moment is sampled along the line at its beam
    center. Between two neighbouring tilts (no more than XSECT_MAX_GAP
    apart) a height takes the value interpolated in elevation angle, as
    GR's slices do; with `fill` off, or where a neighbour has nothing, each
    tilt only fills what its beam covers (+/- half the 0.95 deg beam), so
    the gaps show as the gaps they are. Returns a dict: data [nz, n] float32
    in the moment's own unit (VEL, DV, SRV, SW in m/s), dist_km [n], z_m [nz]
    (above sea level), tilts [(angle, t0)], beams [(angle, height_m [n])],
    meta sweep, t0, t1."""
    idx = volume.fetch()
    cuts = moment_cuts(idx, moment)
    if not cuts:
        return None
    base = _XSECT_SOURCE.get(moment, moment)
    first = volume.read_cut(cuts[0][0], base, idx)
    if first is None:
        return None
    lat0, lon0 = first.lat, first.lon
    alt = float(first.alt_m) if np.isfinite(first.alt_m) else 0.0
    xa, ya = _xy_of(a[0], a[1], lat0, lon0)
    xb, yb = _xy_of(b[0], b[1], lat0, lon0)
    f = np.linspace(0.0, 1.0, n)
    x = xa + f * (xb - xa)
    y = ya + f * (yb - ya)
    ground = np.hypot(x, y)
    az = (np.degrees(np.arctan2(x, y)) + 360.0) % 360.0
    dist_km = f * math.hypot(xb - xa, yb - ya) / 1000.0
    z = np.arange(0.0, top_m + dz_m / 2, dz_m)
    # The elevation angle each (height, point) is seen at from the antenna.
    elev = elevation_of(ground[None, :], z[:, None] - alt)
    if moment == "SRV" and not isinstance(motion, Motion):
        motion = resolve_motion(motion or "bunkers", volume_icao(volume),
                                lat0, lon0, first.t0)
        if motion is None:
            return None
    profile = (vad_profile(volume, idx=idx) if moment in ("DV", "SRV")
               else None)
    samples, angles, tilts, beams = [], [], [], []
    meta = t0 = t1 = None
    for el, _a in cuts:
        sw = first if el == cuts[0][0] else volume.read_cut(el, base, idx)
        if sw is None:
            continue
        if moment == "DV":
            sw = dealias(sw, profile)
        elif moment == "SRV":
            sw = storm_relative(dealias(sw, profile), motion)
        meta = meta or sw
        vals = sw.values()
        e = sw.elevation
        slant, hgt = ground_to_slant(ground, e)
        j = np.round((slant / 1000.0 - sw.first_gate_km) / sw.gate_km)
        row = (np.floor(az / sw.az_spacing).astype(np.int64)) % vals.shape[0]
        inside = (j >= 0) & (j < vals.shape[1])
        j = np.clip(j, 0, vals.shape[1] - 1).astype(np.int64)
        s = vals[row, j].astype(np.float32)
        s[~inside] = np.nan
        samples.append(s)
        angles.append(e)
        tilts.append((round(e, 2), sw.t0))
        beams.append((round(e, 2), (hgt + alt).astype(np.float32)))
        t0 = sw.t0 if t0 is None else min(t0, sw.t0)
        t1 = sw.t1 if t1 is None else max(t1, sw.t1)
        del vals, sw
    if meta is None:
        return None
    o = np.argsort(angles)
    S = np.asarray(samples, dtype=np.float32)[o]
    E = np.asarray(angles, dtype=np.float64)[o]
    cols = np.arange(n)[None, :]
    # Beam-filled: the nearest tilt whose beam covers the height.
    k = np.clip(np.searchsorted(E, elev), 0, len(E) - 1)
    km = np.clip(k - 1, 0, len(E) - 1)
    near = np.where(np.abs(elev - E[km]) < np.abs(elev - E[k]), km, k)
    data = S[near, np.broadcast_to(cols, elev.shape)]
    data[np.abs(elev - E[near]) > BEAM_HALF_DEG] = np.nan
    if fill and len(E) > 1:
        lo = np.clip(np.searchsorted(E, elev) - 1, 0, len(E) - 2)
        hi = lo + 1
        span = E[hi] - E[lo]
        w = ((elev - E[lo]) / np.where(span > 0, span, 1.0)).astype(np.float32)
        between = (w >= 0) & (w <= 1) & (span <= XSECT_MAX_GAP)
        c = np.broadcast_to(cols, elev.shape)
        s_lo, s_hi = S[lo, c], S[hi, c]
        both = between & np.isfinite(s_lo) & np.isfinite(s_hi)
        data = np.where(both, s_lo * (1 - w) + s_hi * w, data)
    return dict(data=data.astype(np.float32),
                dist_km=dist_km.astype(np.float32),
                z_m=z.astype(np.float32), tilts=tilts, beams=beams,
                meta=meta, t0=t0, t1=t1, moment=moment, a=tuple(a),
                b=tuple(b), motion=motion, ground_km=(ground / 1000.0)
                .astype(np.float32), az=az.astype(np.float32))


XSECT_MOMENTS = ("REF", "DV", "SRV", "VEL", "SW", "ZDR", "RHO", "KDP")


def xsect_moment(product):
    """A cross-section's moment from what the pane shows: a Level II code
    (L2ZDR@1.3 -> ZDR, L2VIL -> REF), a Level III one (N0G -> DV, N0C ->
    RHO), or a bare moment name. REF when nothing says otherwise."""
    p = str(product or "").strip().upper()
    got = nexrad_l2.parse_code(p)
    if got is not None:
        p = got[0]
    elif p.startswith("L2"):
        p = p[2:].split("@")[0]
    if p in XSECT_MOMENTS:
        return p
    if p == "PHI":
        return "KDP"
    key = {"B": "REF", "G": "DV", "U": "DV", "S": "SRV", "X": "ZDR",
           "C": "RHO", "K": "KDP"}.get(p[-1:]) if len(p) == 3 else None
    return key or "REF"


def xsect_endpoints_text(a, b):
    return (f"{abs(a[0]):.2f}°{'N' if a[0] >= 0 else 'S'} "
            f"{abs(a[1]):.2f}°{'E' if a[1] >= 0 else 'W'} → "
            f"{abs(b[0]):.2f}°{'N' if b[0] >= 0 else 'S'} "
            f"{abs(b[1]):.2f}°{'E' if b[1] >= 0 else 'W'}")


def now_utc():
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# The probe: one spot, every moment, every tilt (Evan, 2026-09-30: "click a
# gate and read Z, V, SW, ZDR, CC, KDP and beam height at every tilt").
# --------------------------------------------------------------------------
PROBE_MOMENTS = ("REF", "VEL", "SW", "ZDR", "RHO", "KDP")
PROBE_UNITS = {"REF": "dBZ", "VEL": "kt", "SW": "kt", "ZDR": "dB",
               "RHO": "", "KDP": "°/km"}
_MS_TO_KT = 1.0 / 0.514444


def probe(volume, x_km, y_km, moments=PROBE_MOMENTS):
    """What the Level II volume holds over the ground point (`x_km`,
    `y_km` east/north of the radar): one row per elevation the cuts on
    disk cover, lowest first, each with the beam's height there (kft
    above the radar) and every moment the cut carries at that gate --
    velocity and width in knots, NaN where the radar had nothing, "RF"
    where it folded. Only cuts already in the cache file are read: a
    probe never fetches. {az, rng_km, rows: [{tilt, el, h_kft, t, vals:
    {moment: value | None | "RF"}}], moments: the ones any row had}."""
    idx = volume.index()
    rng = math.hypot(x_km, y_km)
    az = math.degrees(math.atan2(x_km, y_km)) % 360.0
    rows = {}
    seen = set()
    for mom in moments:
        for el, angle in moment_cuts(idx, mom):
            if not nexrad_l2.cut_done(idx, el):
                continue
            try:
                sw = volume.read_cut(el, mom, idx)
            except Exception:                            # noqa: BLE001
                sw = None
            if sw is None:
                continue
            key = round(float(angle), 1)
            row = rows.get(key)
            if row is None:
                slant_m, h_m = ground_to_slant(rng * 1000.0, sw.elevation)
                row = rows[key] = {"tilt": key, "el": int(el),
                                   "h_kft": round(float(h_m) / 304.8, 1),
                                   "t": sw.t0.isoformat() if sw.t0 else None,
                                   "vals": {}}
            slant_m, _h = ground_to_slant(rng * 1000.0, sw.elevation)
            r = int(math.floor(az / float(sw.az_spacing))) % sw.shape[0]
            g = int(round((float(slant_m) / 1000.0 - float(sw.first_gate_km))
                          / float(sw.gate_km)))
            if not (0 <= g < sw.shape[1]):
                row["vals"][mom] = None
                continue
            if sw.codes is not None and sw.codes[r, g] == 1:
                row["vals"][mom] = "RF"
                seen.add(mom)
                continue
            v = float(sw.values()[r, g])
            if not math.isfinite(v):
                row["vals"][mom] = None
                continue
            if mom in ("VEL", "SW"):
                v *= _MS_TO_KT
            row["vals"][mom] = round(v, 2 if mom in ("RHO", "KDP") else 1)
            seen.add(mom)
    return {"az": round(az, 1), "rng_km": round(rng, 1),
            "rows": [rows[k] for k in sorted(rows)],
            "moments": [m for m in moments if m in seen]}
