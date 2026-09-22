"""Regression tests for the ECMWF-OD ensemble-mean longitude frame (ecmwf_od._ens_mean).

The 2026-08-09 PEILOU (WP132026) bug: the ENS tf BUFR reports longitude in
[-180, 180], so members that have crossed the dateline come back as -172..-179
while the rest of the cloud still sits at +176. _ens_mean averaged those RAW, so
at 114/120 h -- with 4 of 15 reporting members past 180 -- EEMN landed at 124.8E
and then 72.7E, thousands of km west of every member it was made of. Both the EPS
plate (its white "EPS mean") and the model-guidance plate (the red "ECMWF ens
mean") draw that same EEMN track, so both grew a straight line running off the
west edge of the map, across Japan and out past Qingdao.

No network, no eccodes, no plotting.  Run: ./.venv-1/bin/python3 test_ecmwf_od_meanlon.py"""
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
import numpy as np

import ecmwf_od as E

FAIL = 0


def check(name, ok, detail=""):
    global FAIL
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        FAIL += 1


def wrap180(x):
    """Put a longitude back in the BUFR's own [-180, 180] frame."""
    return ((float(x) + 180.0) % 360.0) - 180.0


def cloud(lons_by_tau, fhrs=None, lat0=20.0):
    """Member dict from a per-tau list of member longitudes (given in deg E, any frame;
    stored wrapped to [-180, 180] the way the BUFR hands them over)."""
    fhrs = fhrs or [12 * k for k in range(len(lons_by_tau))]
    n = len(lons_by_tau[0])
    return {m + 1: {'fhr': list(fhrs),
                    'lat': [lat0 + 0.5 * k for k in range(len(fhrs))],
                    'lon': [wrap180(lons_by_tau[k][m]) for k in range(len(fhrs))],
                    'vmax': [50] * len(fhrs), 'mslp': [990] * len(fhrs)}
            for m in range(n)}


def lon_field(line):
    return line.split(',')[7].strip()


print(__doc__.splitlines()[0])

# 1. Away from the dateline the fold is the identity -- the aid must not move at all.
print("\naway from the dateline (fold is a no-op):")
taus = [[140.0, 141.0, 142.0], [143.0, 144.5, 146.0], [147.0, 149.0, 151.0]]
m = E._ens_mean(cloud(taus))
want = [float(np.mean(t)) for t in taus]
check("mean lon == plain arithmetic mean", np.allclose(m['lon'], want, atol=1e-9),
      f"{[round(x, 3) for x in m['lon']]}")
check("lat/intensity untouched", m['vmax'] == [50, 50, 50] and m['mslp'] == [990, 990, 990])

# 2. The PEILOU case: a minority of the cloud past 180, the rest just short of it.
print("\nsplit cloud straddling 180 (the PEILOU 114/120 h failure):")
split = [176.2, 177.3, 178.9, 179.5, 181.1, 183.6, 187.7]      # 3 of 7 past the dateline
m = E._ens_mean(cloud([[x - 6.0 for x in split], split]))
lo = m['lon'][1]
check("mean stays inside the member cloud",
      min(split) - 1.0 <= lo <= max(split) + 1.0, f"{lo:.1f}E")
check("mean is the true (unwrapped) mean", abs(lo - float(np.mean(split))) < 1e-9,
      f"{lo:.2f} vs {np.mean(split):.2f}")
check("no westward teleport", abs(lo - m['lon'][0] - 6.0) < 1e-9,
      f"114->120h step {lo - m['lon'][0]:+.1f} deg")

# 3. A mean track that marches across 180 must stay continuous and emit E then W.
print("\nmean track crossing 180:")
taus = [[174.0 + 3.0 * k + off for off in (-2.0, -1.0, 0.0, 1.0, 2.0)] for k in range(5)]
m = E._ens_mean(cloud(taus))
steps = np.diff(m['lon'])
check("mean advances 3 deg/tau with no 360 jump", np.allclose(steps, 3.0, atol=1e-9),
      f"steps {[round(s, 1) for s in steps]}")
fields = [lon_field(ln) for ln in E._emit('WP', '13', '2026080918', 'EEMN', m)]
check("ATCF hemispheres flip E->W at the dateline",
      fields == ['1740E', '1770E', '1800E', '1770W', '1740W'], " ".join(fields))

# 4. Same geometry, reflected into the SHem/IO-style negative frame (crossing 0/360 the
#    other way) -- the anchor is the previous tau's mean, so nothing here is WPac-specific.
print("\nmean track crossing the prime meridian:")
taus = [[-6.0 + 3.0 * k + off for off in (-2.0, -1.0, 0.0, 1.0, 2.0)] for k in range(5)]
m = E._ens_mean(cloud(taus))
check("continuous through 0 deg", np.allclose(np.diff(m['lon']), 3.0, atol=1e-9),
      f"{[round(x, 1) for x in m['lon']]}")

print(f"\n{'ALL PASS' if not FAIL else str(FAIL) + ' FAILURE(S)'}")
raise SystemExit(1 if FAIL else 0)
