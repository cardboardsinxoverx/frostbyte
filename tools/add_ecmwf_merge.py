#!/usr/bin/env python3
"""Insert the ECMWF-OD merge block into tropical_wpac.py, once, at the correct anchor.
Run from the project dir:  python add_ecmwf_merge.py
Idempotent + makes a .bak. Uses the SAME variable names/idiom as the FBYT block:
builds the init dict inline from lat/lon/vmax/mslp (there is no shared `init`),
appends to atcf_a_data with the project's ((x or '')+'\\n'+txt).strip() pattern."""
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
import sys

PATH = "tropical_wpac.py"
src = open(PATH, encoding="utf-8").read()

if "ECMWF-OD merge" in src or "fetch_ecmwf_od_atcf" in src:
    print("Already present -- nothing to do."); sys.exit(0)

anchor = ("    # Google DeepMind FGN (GDMN mean + F000-F049 members): NHC's public decks "
          "carry it for")
if anchor not in src:
    print("ANCHOR NOT FOUND (FGN comment changed). Paste lines 2366-2372 and I'll re-key. "
          "Nothing modified."); sys.exit(1)

block = '''    # ECMWF Open Data (IFS HRES + ENS) cyclone tracks -> ECMF deterministic, EP01..EPnn
    # perturbed + EE00 control (EPS family), EEMN mean. CC-BY-4.0 open feed, ~2h lagged,
    # 0.25 deg. Never raises; '' on any failure. Builds its init dict inline like FBYT,
    # and passes the storm name so selection is robust (ECMWF numbers this storm 11W).
    _te = time.monotonic()
    try:
        from ecmwf_od import fetch_ecmwf_od_atcf as _ecmwf_fetch
        _ec_init = None
        if np.isfinite(lat) and np.isfinite(lon) and vmax != 'N/A':
            try:
                _ec_dtg = (_bd['time'][-1].strftime('%Y%m%d%H')
                           if (_bd is not None and len(_bd.get('time', [])))
                           else datetime.now(timezone.utc).replace(
                               minute=0, second=0, microsecond=0).strftime('%Y%m%d%H'))
            except Exception:
                _ec_dtg = datetime.now(timezone.utc).strftime('%Y%m%d%H')
            _ec_init = {'dtg': _ec_dtg, 'lat': float(lat), 'lon': float(lon),
                        'vmax': float(vmax), 'mslp': (float(mslp) if mslp != 'N/A' else None),
                        'name': storm_name}
        if _ec_init:
            ecmwf_txt = await asyncio.to_thread(_ecmwf_fetch, storm_id, _ec_init)
            if ecmwf_txt:
                atcf_a_data = ((atcf_a_data or '') + '\\n' + ecmwf_txt).strip()
                print(f"[DEBUG] ECMWF-OD merge: +{len(ecmwf_txt.splitlines())} lines "
                      f"({time.monotonic() - _te:.1f}s).")
            else:
                print(f"[DEBUG] ECMWF-OD merge: nothing this cycle "
                      f"({time.monotonic() - _te:.1f}s).")
        else:
            print("[DEBUG] ECMWF-OD merge: skipped (no usable initial fix).")
    except ImportError:
        print("[DEBUG] ECMWF-OD merge: ecmwf_od.py not present; skipping.")
    except Exception as _ee:
        print(f"[DEBUG] ECMWF-OD merge failed ({type(_ee).__name__}: {_ee}); continuing.")

'''

new = src.replace(anchor, block + anchor, 1)
if new == src:
    print("Replace failed; nothing modified."); sys.exit(1)

open(PATH + ".bak", "w", encoding="utf-8").write(src)
open(PATH, "w", encoding="utf-8").write(new)
print("Inserted ECMWF-OD merge block before the FGN section.")
print("Backup saved:", PATH + ".bak")
print("Now verify:   grep -n 'ECMWF-OD merge' tropical_wpac.py   (expect 3-4 hits)")
