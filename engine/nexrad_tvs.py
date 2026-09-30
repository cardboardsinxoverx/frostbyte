#!/usr/bin/env python3
"""nexrad_tvs.py -- FrostByte's own tornado vortex signatures, off Level II
velocity.

The radar's TVS has left the public feed: NTV (product 61) went off the
Unidata Level III feed in 2022-05, and what is left -- the TVS column of the
mesocyclone table (NMD) -- fires rarely. On KAMA the evening of 2026-09-29,
with twenty-odd tornado warnings out, it named one TVS in half an hour (and
IEM's NOAAPort copy of the same attributes said the same). Evan asked for a
TVS icon that tracks supercells; this finds them the way the radar's own
Tornado Detection Algorithm does (Mitchell et al. 1998), on the lowest
tilts of each Level II volume -- measured the way a forecaster reads a
couplet off the velocity display rather than the TDA's strict gate pairs,
which on super-resolution data are all noise or nothing:

  1. COUPLETS. Each velocity cut is dealiased
     (nexrad_l2_analysis.dealias) and despeckled: a gate more than 0.6 Vn
     off the median of the five along its radial is a dealiasing slip or
     noise, and is dropped. The couplet at a gate is the strongest outbound
     on the clockwise side minus the strongest inbound on the counter-
     clockwise side, each within COUPLET_KM across the beam and a gate
     either way along it -- delta-V; positive is cyclonic.
  2. WHERE A VORTEX CAN BE. On echo (REF_MIN_DBZ), between RANGE_KM, and
     within CELL_RADIUS_KM of a storm the radar is tracking (NST). Each
     feature says whether its peak is in precipitation (precip_at: the CC
     around it at least CC_MIN at the median, or a compact low-CC core
     inside rain); a circulation needs one that is, or DEEP_TILTS cuts --
     clutter does not reach the third tilt, and lofted debris can blank a
     vortex's CC on two. Checked on KAMA 2026-09-29: the near-radar clutter
     read CC 0.47-0.74, the storms' couplets 0.91-0.98.
  3. 2D FEATURES. Touching couplets of at least FEATURE_MS are one feature,
     its strength its strongest. One running more than FEATURE_MAX_KM
     along the radial is a dealiasing seam, not a vortex.
  4. 3D. Features within ASSOC_KM on the cuts above are one circulation,
     chained upward from the lowest cut that has one; one cut without it
     is stepped over (a range-folded patch, a noisy scan).
  5. TVS: deep (TVS_DEPTH_KM or DEEP_TILTS cuts), the strongest delta-V at
     least TVS_DV_MS (the TDA's 36 m/s, 70 kt) and at least TVS_LOW_DV_MS
     (50 kt) on its lowest cut. Its base on the lowest cut or under BASE_KM
     is a TVS; higher up, an ETVS (elevated). Short of that, a couplet of
     ROT_DV_MS (40 kt) through DEEP_TILTS cuts is ROTATION -- a supercell's
     mesocyclone-scale spin, which is what keeps a supercell tracked
     between the volumes it has a TVS. (KAMA 2026-09-29, the tornado-
     warned storm southwest of Amarillo: 44-65 kt through three and four
     cuts for twenty minutes, 95 kt at 0.5 deg at 01:28Z.)
  6. NOT FIXED. A couplet that sits within STILL_KM of one STILL_MIN or more
     away in time, under a storm moving STILL_KT or more, is a wind farm
     or a clutter target, not a vortex riding its storm (KAMA's turbines
     east of Amarillo made one every volume). drop_fixed() does this over
     a run of volumes.

Only the lowest MAX_TILTS velocity cuts up to MAX_TILT_DEG are read -- the
front of the volume, ~8-10 MB, the same file the Level II velocity pane
grows -- so a detection costs a few seconds, and the storms lane runs it on
the newest volumes only (nexrad_storms.ROT_VOLUMES).

    detect(volume, cells)       one nexrad_l2.Volume -> [candidate]
    drop_fixed(volumes)         candidates over a run -> the ones that move

Each detection: kind ("tvs" or "rot"), x, y (km east/north of the radar),
az, rng_km, dv_kt (the strongest), low_dv_kt, base_kft, top_kft (ARL),
tilts, etvs, src "fb".
Qt-free and matplotlib-free, like nexrad_l2_analysis.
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

import numpy as np

log = logging.getLogger("nexrad_tvs")

MS_TO_KT = 1.0 / 0.514444
KM_TO_KFT = 3.28084

MAX_TILTS = 5                 # distinct velocity cuts read, lowest first
MAX_TILT_DEG = 2.5            # ... up to this angle (0.5 0.9 1.3 1.8 2.4)
RANGE_KM = (10.0, 120.0)      # nearer is clutter's, farther the beam's too wide
CELL_RADIUS_KM = 20.0         # a couplet this near a tracked storm
COUPLET_KM = 1.1              # half-width of the couplet window across the beam
FEATURE_MS = 20.0             # a couplet at least this is a feature (39 kt)
REF_MIN_DBZ = 20.0            # on echo: either side's REF at least this
CC_MIN = 0.80                 # precipitation, not clutter (window median)
FEATURE_MAX_KM = 8.0          # longer along the radial = a dealiasing seam
ASSOC_KM = 2.5                # a feature this near the one below it
TVS_DV_MS = 36.0              # strongest delta-V in the column (70 kt)
TVS_LOW_DV_MS = 25.7          # delta-V on its lowest cut (50 kt)
TVS_DEPTH_KM = 1.5
BASE_KM = 0.6                 # a base this low (ARL) is not elevated
MIN_TILTS = 2
DEEP_TILTS = 3                # this many cuts is deep, whatever the km
ROT_DV_MS = 20.6              # a deep couplet this strong is ROTATION (40 kt)
STILL_KM = 1.5                # a couplet this near ...
STILL_MIN = 10.0              # ... one this many minutes away is fixed clutter
STILL_KT = 10.0               # (only where its storm moves this fast)


def _cut_list(idx):
    """[(el_num, angle)] the velocity cuts to read: the lowest MAX_TILTS
    distinct angles up to MAX_TILT_DEG."""
    import nexrad_l2_analysis as A
    cuts = [(el, a) for el, a in A.moment_cuts(idx, "VEL")
            if a <= MAX_TILT_DEG + 0.2]
    return cuts[:MAX_TILTS]


def _on_grid(ref, sw):
    """REF (dBZ) resampled onto velocity sweep `sw`'s rows and gates, by
    nearest row and gate; NaN where the REF cut has nothing."""
    import nexrad_l2_analysis as A
    vals = ref.values()
    az = A._row_az(sw)
    rows = np.floor(az / float(ref.az_spacing)).astype(int) % vals.shape[0]
    rng = A._gate_km(sw)
    gates = np.rint((rng - float(ref.first_gate_km))
                    / float(ref.gate_km)).astype(int)
    ok = (gates >= 0) & (gates < vals.shape[1])
    out = np.full(sw.shape, np.nan, dtype=np.float32)
    out[:, ok] = vals[np.ix_(rows, gates[ok])]
    return out


def _near_cells(sw, cells):
    """bool [rows, gates]: gates within CELL_RADIUS_KM of any cell, and
    inside RANGE_KM."""
    import nexrad_l2_analysis as A
    az = np.radians(A._row_az(sw))[:, None]
    rng = A._gate_km(sw)[None, :] * math.cos(math.radians(sw.elevation))
    gx, gy = rng * np.sin(az), rng * np.cos(az)
    near = np.zeros(sw.shape, dtype=bool)
    for c in cells:
        near |= np.hypot(gx - float(c["x"]), gy - float(c["y"])) \
            <= CELL_RADIUS_KM
    return near & (rng >= RANGE_KM[0]) & (rng <= RANGE_KM[1])


def _despeckle(v, vn):
    """`v` with every gate more than 0.6 Vn off the median of the five
    along its radial set to NaN."""
    from numpy.lib.stride_tricks import sliding_window_view
    pad = np.pad(v, ((0, 0), (2, 2)), constant_values=np.nan)
    with np.errstate(all="ignore"):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            med = np.nanmedian(sliding_window_view(pad, 5, axis=1), axis=-1)
    return np.where(np.abs(v - med) > 0.6 * vn, np.nan, v)


def couplet_dv(v, az_spacing, gate_km_arr):
    """delta-V (m/s) at every gate of velocity `v` [rows, gates]: the
    strongest outbound in rows k+1..k+n minus the strongest inbound in rows
    k-n+1..k, each over three gates along the radial, n radials spanning
    at most COUPLET_KM at that range (at least one). NaN where either side
    has nothing."""
    from scipy.ndimage import maximum_filter1d, minimum_filter1d
    hi = maximum_filter1d(np.where(np.isfinite(v), v, -1e3), 3, axis=1)
    lo = minimum_filter1d(np.where(np.isfinite(v), v, 1e3), 3, axis=1)
    out = np.full(v.shape, np.nan, dtype=np.float32)
    span = np.radians(float(az_spacing)) * np.asarray(gate_km_arr)
    for n in range(1, 5):
        cols = span * n <= COUPLET_KM if n > 1 else np.ones(span.shape, bool)
        if not cols.any():
            break
        right = np.max([np.roll(hi, -s, axis=0) for s in range(1, n + 1)],
                       axis=0)
        left = np.min([np.roll(lo, s, axis=0) for s in range(0, n)], axis=0)
        d = np.where((right > -999) & (left < 999), right - left, np.nan)
        d[:, ~cols] = np.nan
        out = np.fmax(out, d)
    return out


def precip_at(cc, row, gate):
    """Whether the CC around (row, gate) -- three radials either side, four
    gates either way -- is precipitation: its median at least CC_MIN, or
    its upper quartile at least 0.85, the low values a compact core (a
    debris signature inside rain). No CC there: not screened."""
    rows = np.arange(row - 3, row + 4) % cc.shape[0]
    blk = cc[rows, max(0, gate - 4):gate + 5]
    blk = blk[np.isfinite(blk)]
    if blk.size < 5:
        return True
    return bool(np.median(blk) >= CC_MIN
                or np.percentile(blk, 75) >= 0.85)


def features(dv, ref=None, cc=None, cells=()):
    """The 2D features of one dealiased velocity sweep `dv` (a Sweep in
    m/s): [{x, y, az, rng_km, h_km, dv_ms}], strongest first. `ref` and
    `cc` are the same angle's REF and RHO sweeps (None: not screened on
    them), `cells` the volume's NST cells (x, y km)."""
    import nexrad_l2_analysis as A
    from scipy import ndimage
    if not cells:
        return []
    v = _despeckle(dv.values().astype(np.float32), float(dv.nyquist_ms))
    ok = _near_cells(dv, cells)
    if ref is not None:
        echo = _on_grid(ref, dv) >= REF_MIN_DBZ
        ok &= echo | np.roll(echo, -1, axis=0)
    ccg = _on_grid(cc, dv) if cc is not None else None
    rng = A._gate_km(dv)
    delta = couplet_dv(v, dv.az_spacing, rng)
    delta[~ok] = np.nan
    feat = np.nan_to_num(delta, nan=0.0) >= FEATURE_MS
    if not feat.any():
        return []
    lab, _n = ndimage.label(feat, structure=np.ones((3, 3), dtype=bool))
    az = A._row_az(dv)
    el = dv.elevation
    ce = math.cos(math.radians(el))
    out = []
    for i, sl in enumerate(ndimage.find_objects(lab), start=1):
        if sl is None:
            continue
        m = lab[sl] == i
        g = np.flatnonzero(m.any(axis=0))
        if (g.max() - g.min() + 1) * float(dv.gate_km) > FEATURE_MAX_KM:
            continue
        blk = np.where(m, delta[sl], -1.0)
        rr, gg = np.unravel_index(int(np.argmax(blk)), m.shape)
        row, gate = rr + sl[0].start, gg + sl[1].start
        # The vortex sits between the inbound and outbound sides: the
        # edge after row k.
        a = (az[row] + 0.5 * float(dv.az_spacing)) % 360.0
        r_slant = float(rng[gate])
        r = r_slant * ce
        h = float(A.beam_height_m(r_slant * 1000.0, el)) / 1000.0
        out.append({"x": r * math.sin(math.radians(a)),
                    "y": r * math.cos(math.radians(a)),
                    "az": a, "rng_km": r, "h_km": h,
                    "dv_ms": float(blk[rr, gg]),
                    "cc_ok": ccg is None or precip_at(ccg, row, gate)})
    out.sort(key=lambda f: -f["dv_ms"])
    return out


def associate(per_tilt):
    """Chain each cut's features upward (per_tilt: [features] lowest cut
    first) into circulations: [[(tilt index, feature)], ...]."""
    used = [set() for _ in per_tilt]
    chains = []
    for t0, feats in enumerate(per_tilt):
        for i, f in enumerate(feats):
            if i in used[t0]:
                continue
            used[t0].add(i)
            chain = [(t0, f)]
            last = f
            t = t0 + 1
            while t < len(per_tilt):
                found = None
                for tt in (t, t + 1)[:2]:
                    if tt >= len(per_tilt):
                        break
                    best, gap = None, ASSOC_KM
                    for j, g in enumerate(per_tilt[tt]):
                        if j in used[tt]:
                            continue
                        d = math.hypot(g["x"] - last["x"], g["y"] - last["y"])
                        if d <= gap:
                            best, gap = j, d
                    if best is not None:
                        found = (tt, best)
                        break
                if found is None:
                    break
                tt, j = found
                used[tt].add(j)
                last = per_tilt[tt][j]
                chain.append((tt, last))
                t = tt + 1
            chains.append(chain)
    return chains


def classify(chain, n_tilts=None):
    """A chain as a detection dict ("tvs" or "rot"), or None."""
    if len(chain) < MIN_TILTS:
        return None
    t_base, base = chain[0]
    dv_max = max(f["dv_ms"] for _t, f in chain)
    top = chain[-1][1]
    depth = top["h_km"] - base["h_km"]
    deep = len(chain) >= DEEP_TILTS or depth >= TVS_DEPTH_KM
    in_rain = (len(chain) >= DEEP_TILTS
               or any(f.get("cc_ok", True) for _t, f in chain))
    if not (deep and in_rain):
        return None
    if dv_max >= TVS_DV_MS and base["dv_ms"] >= TVS_LOW_DV_MS:
        kind = "tvs"
    elif dv_max >= ROT_DV_MS and len(chain) >= DEEP_TILTS:
        kind = "rot"
    else:
        return None
    elevated = kind == "tvs" and t_base > 0 and base["h_km"] > BASE_KM
    return {"kind": kind, "x": round(base["x"], 2), "y": round(base["y"], 2),
            "az": round(base["az"], 1), "rng_km": round(base["rng_km"], 1),
            "dv_kt": int(round(dv_max * MS_TO_KT)),
            "low_dv_kt": int(round(base["dv_ms"] * MS_TO_KT)),
            "base_kft": round(base["h_km"] * KM_TO_KFT, 1),
            "top_kft": round(top["h_km"] * KM_TO_KFT, 1),
            "tilts": len(chain), "etvs": bool(elevated), "src": "fb"}


def detect(volume, cells, session=None):
    """TVS / ETVS candidates in one Level II volume (a nexrad_l2.Volume),
    strongest first, or None when its velocity could not be read. `cells`
    are the same volume's NST cells: nothing is looked for away from them.
    Candidates, because a fixed target passes every test one volume can
    make -- drop_fixed() over a run of volumes is the last."""
    import nexrad_l2
    import nexrad_l2_analysis as A
    cells = [c for c in cells or () if "x" in c and "y" in c]
    if not cells:
        return []
    el, idx = volume.ensure_cut("VEL", MAX_TILT_DEG, session=session)
    if el is None:
        return None
    per_tilt = []
    for el_num, angle in _cut_list(idx):
        sw = volume.read_cut(el_num, "VEL", idx)
        if sw is None:
            break                    # a live volume not there yet
        side = {}
        for mom in ("REF", "RHO"):
            c = nexrad_l2.choose_cut(idx, mom, angle)
            side[mom] = volume.read_cut(c, mom, idx) if c is not None \
                else None
        with A.warnings_off():
            dv = A.dealias(sw)
        per_tilt.append(features(dv, side["REF"], side["RHO"], cells))
    if not per_tilt:
        return None
    dets = [d for d in (classify(c, len(per_tilt))
                        for c in associate(per_tilt)) if d]
    # Two chains on one vortex (a feature split on its lowest cut): keep
    # the strongest within ASSOC_KM, a TVS before a rotation.
    dets.sort(key=lambda d: (d["kind"] != "tvs", -d["dv_kt"]))
    kept = []
    for d in dets:
        if all(math.hypot(d["x"] - k["x"], d["y"] - k["y"]) > ASSOC_KM
               for k in kept):
            kept.append(d)
    return kept


def drop_fixed(run):
    """`run`: [(valid datetime, [candidate], {cell id: cell})] over a run
    of volumes. Returns {index in run: [candidate]} with the fixed ones
    gone: a candidate within STILL_KM of another volume's, STILL_MIN or
    more apart in time, where its storm (the nearest cell, CELL_RADIUS_KM)
    moves STILL_KT or more. A storm that barely moves keeps them all --
    there, still is what a slow tornado looks like too."""
    out = {}
    for i, (t, cands, cells) in enumerate(run):
        keep = []
        for d in cands or ():
            cell = nearest_cell(d, cells.values())
            moving = cell is not None and (cell.get("spd_kt") or 0) >= STILL_KT
            fixed = moving and any(
                abs((t2 - t).total_seconds()) >= STILL_MIN * 60
                and any(math.hypot(d["x"] - o["x"], d["y"] - o["y"])
                        <= STILL_KM for o in (c2 or ()))
                for j, (t2, c2, _cl) in enumerate(run) if j != i)
            if not fixed:
                keep.append(d)
        out[i] = keep
    return out


def nearest_cell(d, cells):
    """The NST cell nearest detection `d`, within CELL_RADIUS_KM, or
    None."""
    best, gap = None, CELL_RADIUS_KM
    for c in cells:
        g = math.hypot(float(c["x"]) - d["x"], float(c["y"]) - d["y"])
        if g <= gap:
            best, gap = c, g
    return best
