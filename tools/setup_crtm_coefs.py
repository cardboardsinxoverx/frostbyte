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
import os
import shutil
import subprocess
import sys

# We prefer GOES-R (abi_gr) because that is what your weather map needs.
# We accept AIRS (airs_aqua) as a backup just to prove CRTM works.
TARGETS = [
    {"sensor": "abi_gr", "files": ["abi_gr.SpcCoeff.bin", "abi_gr.TauCoeff.bin"]},
    {"sensor": "airs_aqua", "files": ["airs_aqua.SpcCoeff.bin", "airs_aqua.TauCoeff.bin"]}
]

def find_real_file(filename):
    """Finds a file on the system, ignoring broken symlinks."""
    print(f"  Searching for real {filename}...")
    # Search common locations first to be fast
    search_paths = [
        "/home/desoxyn/local/crtm",
        "/home/desoxyn/crtm_build",
        "/home/desoxyn"
    ]
    
    for base in search_paths:
        cmd = ["find", base, "-name", filename, "-type", "f"]
        try:
            result = subprocess.check_output(cmd, stderr=subprocess.DEVNULL).decode().strip()
            if result:
                # Return the first match that is actually a file
                for line in result.split('\n'):
                    if os.path.isfile(line) and os.path.getsize(line) > 0:
                        return line
        except:
            continue
    return None

def update_helper(sensor_id):
    """Rewrites crtm_helper.py with the found sensor ID."""
    print(f"  Updating crtm_helper.py to use sensor: {sensor_id}")
    script_content = f"""#!/usr/bin/env python
from __future__ import annotations
import logging
import os
import numpy as np
from typing import Dict, Any, Optional

HAS_CRTM_BINDING = False
_binding = None

try:
    import crtm as _crtm
    _binding = _crtm
    HAS_CRTM_BINDING = True
except Exception:
    try:
        import pyCRTM as _pycrtm
        _binding = _pycrtm
        HAS_CRTM_BINDING = True
    except Exception:
        try:
            import pycrtm as _pycrtm2
            _binding = _pycrtm2
            HAS_CRTM_BINDING = True
        except Exception:
            logging.info("No CRTM Python binding detected.")

def is_available() -> bool:
    return HAS_CRTM_BINDING

def compute_bt_for_channel(profiles: Dict[str, np.ndarray], channel: int, options: Optional[Dict[str, Any]] = None) -> Optional[np.ndarray]:
    if not is_available():
        return None

    # Check for required profile keys
    required = ("p", "t", "q", "ts", "ps")
    if not all(k in profiles for k in required):
        logging.error("Missing profile keys for CRTM.")
        return None

    # Try pyCRTM (JCSDA) logic
    if hasattr(_binding, 'pycrtm') and hasattr(_binding, 'profilesCreate'):
        try:
            return _compute_bt_pycrtm(profiles, channel, _binding)
        except Exception as exc:
            logging.warning(f"pyCRTM forward failed: {{exc}}")
            return None
    return None

def _compute_bt_pycrtm(profiles: Dict[str, np.ndarray], channel: int, bind) -> Optional[np.ndarray]:
    p_data, t_data, q_data = profiles['p'], profiles['t'], profiles['q']
    
    # Normalize dimensions
    if p_data.shape[0] > p_data.shape[1] and p_data.ndim == 2:
        p_arr, t_arr, q_arr = p_data.T, t_data.T, q_data.T
    else:
        p_arr, t_arr, q_arr = p_data, t_data, q_data

    ncol, nlev = p_arr.shape
    prof = bind.profilesCreate(ncol, nlev)
    
    prof.P[:,:] = np.ascontiguousarray(p_arr, dtype=np.float64)
    prof.T[:,:] = np.ascontiguousarray(t_arr, dtype=np.float64)
    prof.Q[:,:] = np.ascontiguousarray(q_arr, dtype=np.float64)
    
    if profiles.get('ts') is not None:
        prof.surfaceTemperatures[:ncol] = profiles['ts'].flatten()[:ncol]
    if profiles.get('ps') is not None:
        prof.Pi[:ncol] = profiles['ps'].flatten()[:ncol]

    # Zero out geometry
    zenith = np.zeros(ncol, dtype=np.float64)
    scan = np.zeros(ncol, dtype=np.float64)
    azimuth = np.zeros(ncol, dtype=np.float64)
    solar = np.zeros((ncol, 2), dtype=np.float64)
    lat = np.zeros(ncol, dtype=np.float64)
    lon = np.zeros(ncol, dtype=np.float64)
    height = np.zeros(ncol, dtype=np.float64)
    
    year = np.full(ncol, 2025, dtype=np.int32)
    month = np.full(ncol, 11, dtype=np.int32)
    day = np.full(ncol, 28, dtype=np.int32)
    
    # ABSOLUTE PATH to current dir
    coeff_path = os.getcwd()
    if not coeff_path.endswith('/'):
        coeff_path += '/'
    
    sensor_id = '{sensor_id}'
    
    if not os.path.exists(coeff_path):
        return None

    # Channel selection (1-based)
    channel_subset = np.array([channel + 1], dtype=np.int32)

    # Derived layers
    pressurelayers = (prof.P[:, :-1] + prof.P[:, 1:]) / 2.0
    temperaturelayers = (prof.T[:, :-1] + prof.T[:, 1:]) / 2.0
    trace_conc = np.zeros((ncol, nlev-1, 1), dtype=np.float64)
    
    try:
        tb = bind.pycrtm.wrap_forward(
            coeff_path, 0, sensor_id, channel_subset, 0, '', '', '', '', 
            1, 0, '', '', '', 
            zenith, scan, azimuth, solar, lat, lon, height, 
            0, 0, year, month, day, 
            prof.P, pressurelayers, temperaturelayers, trace_conc, 
            np.array([1], dtype=np.int32), np.zeros(ncol, dtype=np.int32), 
            prof.surfaceTemperatures, np.ones((ncol, 4), dtype=np.float64), 
            np.zeros(ncol, dtype=np.float64), np.zeros(ncol, dtype=np.float64), 
            np.zeros(ncol, dtype=np.float64), np.zeros(ncol, dtype=np.float64), 
            np.zeros(ncol, dtype=np.int32), np.zeros(ncol, dtype=np.int32), 
            np.zeros(ncol, dtype=np.int32), np.zeros(ncol, dtype=np.int32), 
            np.zeros(ncol, dtype=np.int32), 
            1, # IceType
            1  # nthreads
        )
        return tb
    except Exception as e:
        logging.error(f"pyCRTM wrap_forward failed: {{e}}")
        return None
"""
    with open("crtm_helper.py", "w") as f:
        f.write(script_content)

def main():
    found_any = False
    
    for target in TARGETS:
        sensor = target["sensor"]
        files = target["files"]
        print(f"Looking for {sensor} coefficients...")
        
        found_paths = []
        for f in files:
            path = find_real_file(f)
            if path:
                found_paths.append(path)
            else:
                print(f"  -> Could not find real file for {f}")
                break
        
        if len(found_paths) == len(files):
            print(f"SUCCESS: Found all files for {sensor}!")
            for src in found_paths:
                dst = os.path.join(os.getcwd(), os.path.basename(src))
                if os.path.exists(dst):
                    os.remove(dst)
                shutil.copy2(src, dst)
                print(f"  Copied {src} -> ./")
            
            update_helper(sensor)
            
            # Run test
            print(f"\nRunning verification test for {sensor}...")
            # If ABI (GOES), test channel 13. If AIRS, test channel 399.
            test_chan = 12 if sensor == 'abi_gr' else 399 # 12 index = 13 channel
            
            # Update test script dynamically
            with open("test_crtm_fix.py", "r") as f:
                lines = f.readlines()
            with open("test_crtm_fix.py", "w") as f:
                for line in lines:
                    if "channel =" in line:
                        f.write(f"    channel = {test_chan} \n")
                    else:
                        f.write(line)
            
            subprocess.call([sys.executable, "test_crtm_fix.py"])
            found_any = True
            break
            
    if not found_any:
        print("\nCRITICAL FAILURE: Could not find ANY valid coefficient files on this system.")
        print("We cannot run CRTM without them. Please download 'abi_gr.SpcCoeff.bin' and 'abi_gr.TauCoeff.bin'")
        print("and place them manually in: " + os.getcwd())

if __name__ == "__main__":
    main()
